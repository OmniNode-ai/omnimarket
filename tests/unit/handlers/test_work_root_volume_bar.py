# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The installer, the serve and the disk watermark judge a volume's free space against one floor per host (OMN-28167).

The floor is read from the settings store only. No percent of the volume decides anything, and a host with no stored
floor is refused by name.
"""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType

import pytest
import yaml
from pydantic import ValidationError

from omnimarket.handlers.node_overlay_reader import NodeOverlayNotFoundError
from omnimarket.handlers.work_root_volume_bar import (
    ModelVolumeReading,
    VolumeReader,
    WorkRootVolumeError,
    read_live_volume,
    refuse_work_root_under_floor,
)
from omnimarket.models.model_volume_floor import ModelVolumeFloorsOverlay
from omnimarket.nodes.node_host_installer_serve_units.handlers import (
    handler_serve_units,
)
from omnimarket.nodes.node_lab_disk_watermark_effect import runtime_lab_disk_watermark
from omnimarket.nodes.node_lab_disk_watermark_effect.handlers import (
    handler_lab_disk_watermark,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.handlers.disk_alarm import (
    volume_faults,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.handlers.handler_lab_disk_watermark import (
    HandlerLabDiskWatermark,
    Usage,
    WatermarkRefusalError,
    read_paged_volumes,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.handlers.inode_alarm import (
    InodeUsage,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.models.model_lab_disk_watermark import (
    ModelLabDiskWatermarkGrowthReading,
    ModelLabDiskWatermarkRequest,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.models.model_lab_disk_watermark import (
    ModelVolumeReading as ModelVolumeReading_,
)
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingValueInvalidError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from omnimarket.nodes.node_reading_writer_effect.protocols import ModelAppendOutcome
from tests.nodes.node_host_installer_serve_units.test_host_serve_units import Host
from tests.unit.nodes.node_overlay_setting_set.support import ACTOR, build

GIB = 1024**3


def _volume(total_gib: int, used_percent: int) -> VolumeReader:
    """A reader whose volume is ``used_percent`` used of ``total_gib``."""

    def reader(path: Path) -> ModelVolumeReading:
        used = total_gib * GIB * used_percent // 100
        return ModelVolumeReading(
            path=str(path), used_bytes=used, available_bytes=total_gib * GIB - used
        )

    return reader


def _free_bytes(free: int) -> VolumeReader:
    def reader(path: Path) -> ModelVolumeReading:
        return ModelVolumeReading(path=str(path), used_bytes=0, available_bytes=free)

    return reader


def _floors(floor_gb: float, host: str = "host-a") -> ModelVolumeFloorsOverlay:
    return ModelVolumeFloorsOverlay.model_validate(
        {"hosts": [{"name": host, "free_floor_gb": floor_gb}]}
    )


@pytest.mark.parametrize(("total", "percent"), [(10000, 92), (4000, 95)])
def test_free_space_floor_admits_a_big_volume_past_any_percent_with_room(
    total: int, percent: int
) -> None:
    reading = refuse_work_root_under_floor(
        Path("/data/work"), floor_gb=200, reader=_volume(total, percent)
    )
    assert reading.available_bytes >= 200 * GIB


def test_free_space_floor_refuses_a_small_volume_at_80_percent_without_room() -> None:
    with pytest.raises(WorkRootVolumeError, match="below the 200 GiB free space floor"):
        refuse_work_root_under_floor(
            Path("/data/work"), floor_gb=200, reader=_volume(500, 80)
        )


def test_free_space_floor_admits_at_the_floor_and_refuses_one_byte_below() -> None:
    refuse_work_root_under_floor(
        Path("/data/work"), floor_gb=50, reader=_free_bytes(50 * GIB)
    )
    with pytest.raises(WorkRootVolumeError):
        refuse_work_root_under_floor(
            Path("/data/work"), floor_gb=50, reader=_free_bytes(50 * GIB - 1)
        )


def test_free_space_floor_refuses_a_volume_that_cannot_be_read() -> None:
    def broken(path: Path) -> ModelVolumeReading:
        raise OSError("input/output error")

    with pytest.raises(WorkRootVolumeError, match="could not be read"):
        refuse_work_root_under_floor(Path("/srv/work"), floor_gb=1, reader=broken)


def test_free_space_floor_reads_the_live_volume(tmp_path: Path) -> None:
    """statvfs of the root's volume, through the nearest existing parent for a root not created yet."""
    root = tmp_path / "not" / "yet" / "work"
    reading = read_live_volume(root)
    stat = os.statvfs(tmp_path)
    assert reading.available_bytes == pytest.approx(
        stat.f_bavail * stat.f_frsize, rel=0.01
    )
    live = reading.available_bytes / GIB
    with pytest.raises(WorkRootVolumeError):
        refuse_work_root_under_floor(root, floor_gb=live + 5)
    assert refuse_work_root_under_floor(root, floor_gb=live / 2).path == str(root)


def test_free_space_floor_is_the_stored_value_of_the_named_host(
    tmp_path: Path,
) -> None:
    both = ModelVolumeFloorsOverlay.model_validate(
        {
            "hosts": [
                {"name": "host-b", "free_floor_gb": 75},
                {"name": "host-a", "free_floor_gb": 120},
            ]
        }
    )
    reading = _watermark(tmp_path, 500, 10, both).handle(
        ModelLabDiskWatermarkRequest(
            host_name="host-a", overlay_file=str(_overlay(tmp_path))
        )
    )
    assert reading.free_floor_gb == 120


@pytest.mark.parametrize(
    "failure",
    [
        NodeOverlayNotFoundError("none stored", overlay_id="lab_volume_floors"),
        ConnectionError("no broker"),
    ],
)
def test_free_space_floor_refuses_by_name_when_the_store_gives_no_record(
    tmp_path: Path, failure: Exception
) -> None:
    def reader() -> ModelVolumeFloorsOverlay:
        raise failure

    host = Host(tmp_path)
    installed = host.handler(floors=reader).handle(host.request())
    assert installed.status == "refused"
    assert installed.reason == "volume-floor-missing"
    watermark = _watermark(tmp_path, 100, 10, _floors(1))
    watermark.floors = reader
    with pytest.raises(WatermarkRefusalError) as refused:
        watermark.handle(
            ModelLabDiskWatermarkRequest(
                host_name="host-a", overlay_file=str(_overlay(tmp_path))
            )
        )
    for text, name in ((installed.stderr, "pool-a"), (str(refused.value), "host-a")):
        assert f"lab_volume_floors hosts[{name}].free_floor_gb" in text
        assert type(failure).__name__ in text


@pytest.mark.parametrize("value", [0, -1])
def test_free_space_floor_refuses_a_floor_that_holds_nothing(value: int) -> None:
    with pytest.raises(ValidationError):
        _floors(value)


def test_free_space_floor_names_a_host_once() -> None:
    with pytest.raises(ValidationError, match="declared once"):
        ModelVolumeFloorsOverlay.model_validate(
            {
                "hosts": [
                    {"name": "host-a", "free_floor_gb": 1},
                    {"name": "host-a", "free_floor_gb": 2},
                ]
            }
        )


class _Store:
    def __init__(self, document: object | None) -> None:
        self.document = document
        self.asked: list[str] = []

    async def read_current(self, overlay_id: str) -> dict[str, object] | None:
        self.asked.append(overlay_id)
        return None if self.document is None else {"document": self.document}


@pytest.mark.parametrize("module", [handler_serve_units, handler_lab_disk_watermark])
def test_free_space_floor_is_read_from_the_declared_settings_store(
    monkeypatch: pytest.MonkeyPatch, module: ModuleType
) -> None:
    store = _Store({"hosts": [{"name": "host-a", "free_floor_gb": 90}]})
    monkeypatch.setattr(module, "declared_store_from_inputs", lambda _id: store)
    assert module.read_volume_floors().hosts[0].free_floor_gb == 90
    assert store.asked == ["lab_volume_floors"]


@pytest.mark.parametrize("module", [handler_serve_units, handler_lab_disk_watermark])
def test_free_space_floor_is_read_as_settings_get_reads_it_without_a_declared_store(
    monkeypatch: pytest.MonkeyPatch, module: ModuleType
) -> None:
    monkeypatch.setattr(module, "declared_store_from_inputs", lambda _id: None)
    monkeypatch.setattr(
        "omnimarket.nodes.node_hook_cloud_send_effect.adapters.adapter_settings_source.live_store_document",
        lambda _id: {"hosts": [{"name": "host-a", "free_floor_gb": 33}]},
    )
    assert module.read_volume_floors().hosts[0].free_floor_gb == 33


# -- the disk watermark and the serve ------------------------------------------------------


def _overlay(tmp_path: Path) -> Path:
    path = tmp_path / "overlay.yaml"
    path.write_text(
        yaml.safe_dump(
            {
                "hosts": [
                    {
                        "name": "host-a",
                        "scheduler": "systemd-user",
                        "reading_file": "$HOME/state/host-a.json",
                        "admission_floor_gb": 5,
                        # Stored rows still carry percent marks; they judge nothing.
                        "volumes": [
                            {"path": "/data", "warn_percent": 80, "page_percent": 85}
                        ],
                    }
                ]
            }
        )
    )
    return path


def _watermark(
    tmp_path: Path,
    total_gib: int,
    used_percent: int,
    floors: ModelVolumeFloorsOverlay,
) -> HandlerLabDiskWatermark:
    used = total_gib * GIB * used_percent // 100
    return HandlerLabDiskWatermark(
        usage=lambda _path: Usage(total_gib * GIB, used, total_gib * GIB - used),
        now=lambda: datetime(2026, 12, 29, 12, 0, tzinfo=UTC),
        home=tmp_path,
        floors=lambda: floors,
        cleanup_units=lambda: (),
        mounts=lambda: "",
    )


def _read_once(
    tmp_path: Path, total: int, percent: int, floor: float
) -> tuple[str, dict[str, object]]:
    reading = _watermark(tmp_path, total, percent, _floors(floor)).handle(
        ModelLabDiskWatermarkRequest(
            host_name="host-a", overlay_file=str(_overlay(tmp_path))
        )
    )
    written = json.loads((tmp_path / "state" / "host-a.json").read_text())
    return reading.level, written


def test_free_space_floor_watermark_keeps_a_big_volume_at_92_percent(
    tmp_path: Path,
) -> None:
    level, written = _read_once(tmp_path, 4000, 92, 200)
    assert level == "ok"
    assert "free_floor_gb" not in written
    assert (tmp_path / "state" / "host-a.json.floor-gb").read_text() == "200.0\n"


def test_free_space_floor_watermark_pages_a_small_volume_at_80_percent(
    tmp_path: Path,
) -> None:
    level, _ = _read_once(tmp_path, 500, 80, 200)
    assert level == "page"


@pytest.mark.parametrize(("floor", "level"), [(100, "ok"), (101, "page")])
def test_free_space_floor_watermark_boundary(
    tmp_path: Path, floor: float, level: str
) -> None:
    assert _read_once(tmp_path, 1000, 90, floor)[0] == level


def test_free_space_floor_watermark_refuses_by_name_a_host_with_no_value(
    tmp_path: Path,
) -> None:
    handler = _watermark(tmp_path, 1000, 10, _floors(1, "host-z"))
    with pytest.raises(WatermarkRefusalError) as refused:
        handler.handle(
            ModelLabDiskWatermarkRequest(
                host_name="host-a", overlay_file=str(_overlay(tmp_path))
            )
        )
    assert "lab_volume_floors hosts[host-a].free_floor_gb" in str(refused.value)
    assert not (tmp_path / "state").exists()


def test_free_space_floor_watermark_refuses_a_floor_placement_would_reach_first(
    tmp_path: Path,
) -> None:
    with pytest.raises(WatermarkRefusalError, match="not above the 5 GB admission"):
        _read_once(tmp_path, 1000, 10, 5)


def _served(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[str, ...]:
    """The lines the serve advertises, read from the reading file the watermark wrote."""
    monkeypatch.setenv("ONEX_LAB_DISK_WATERMARK_OVERLAY", str(_overlay(tmp_path)))
    monkeypatch.setenv("ONEX_SETTINGS_STORE_KIND", "")
    monkeypatch.setattr(
        "omnimarket.handlers.node_overlay_reader._declared_store",
        lambda *_args, **_kwargs: None,
    )
    return read_paged_volumes("host-a", os.environ, tmp_path)


def test_free_space_floor_serve_line_names_the_floor_and_its_setting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _read_once(tmp_path, 500, 80, 200)
    (line,) = _served(tmp_path, monkeypatch)
    assert line.startswith(
        "/data has 100.0 GiB free, below the 200 GiB free space floor"
    )
    assert "needs 100.0 GiB more free" in line
    assert "lab_volume_floors hosts[host-a].free_floor_gb" in line
    assert "percent" not in line


def test_free_space_floor_serve_line_of_an_earlier_reading_names_the_missing_floor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _read_once(tmp_path, 500, 80, 200)
    target = tmp_path / "state" / "host-a.json"
    target.with_name(f"{target.name}.floor-gb").unlink()
    (line,) = _served(tmp_path, monkeypatch)
    assert line.startswith("/data has 100.0 GiB free, paged by an earlier reading")
    assert "lab_volume_floors hosts[host-a].free_floor_gb" in line


# -- the installer -------------------------------------------------------------------------


@pytest.mark.parametrize("mode", ["dry-run", "install"])
def test_free_space_floor_installer_refuses_by_name_a_host_with_no_value(
    tmp_path: Path, mode: str
) -> None:
    host = Host(tmp_path)
    result = host.handler(floors=lambda: _floors(1, "pool-z")).handle(
        host.request(mode=mode)
    )
    assert result.status == "refused"
    assert result.reason == "volume-floor-missing"
    assert result.exit_code == 2
    assert "lab_volume_floors hosts[pool-a].free_floor_gb" in result.stderr
    assert not any(argv[0] == "systemctl" for argv in host.commands)


@pytest.mark.parametrize(
    ("total", "percent", "status"),
    [(10000, 92, "success"), (500, 80, "refused")],
)
def test_free_space_floor_installer_judges_the_room_and_not_the_percent(
    tmp_path: Path, total: int, percent: int, status: str
) -> None:
    host = Host(tmp_path)
    result = host.handler(volume=_volume(total, percent)).handle(host.request())
    assert result.status == status, result.stderr


# -- the system drive ----------------------------------------------------------------------


def _two_drives(tmp_path: Path, growth: bool = False) -> Path:
    """A host with its system drive and one data drive; the store's volume floor for the system drive is 40 GiB."""
    row: dict[str, object] = {
        "name": "host-a",
        "scheduler": "systemd-user",
        "reading_file": "$HOME/state/host-a.json",
        "admission_floor_gb": 5,
        "volumes": [{"path": "/"}, {"path": "/data"}],
    }
    if growth:
        row["growth"] = {"page_hours_to_floor": 12, "min_span_minutes": 30}
    path = tmp_path / "overlay.yaml"
    path.write_text(
        yaml.safe_dump({"hosts": [row], "volume_floor": {"free_floor_gb": 40}})
    )
    return path


def _read_drives(
    tmp_path: Path, free_gib: dict[str, int], hour: int = 12, growth: bool = False
) -> ModelLabDiskWatermarkGrowthReading:
    handler = _watermark(tmp_path, 1000, 10, _floors(92))
    handler.usage = lambda path: Usage(
        1000 * GIB, (1000 - free_gib[path]) * GIB, free_gib[path] * GIB
    )
    handler.now = lambda: datetime(2026, 12, 29, hour, 0, tzinfo=UTC)
    return handler.handle(
        ModelLabDiskWatermarkRequest(
            host_name="host-a", overlay_file=str(_two_drives(tmp_path, growth))
        )
    )


def test_free_space_floor_never_judges_the_system_drive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """46 GiB free on the system drive and room on the data drive closes no test place."""
    reading = _read_drives(tmp_path, {"/": 46, "/data": 500})
    assert reading.level == "ok"
    assert [volume.level for volume in reading.volumes] == ["ok", "ok"]
    assert _served(tmp_path, monkeypatch) == ()


def test_free_space_floor_still_pages_the_data_drive_beside_a_low_system_drive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reading = _read_drives(tmp_path, {"/": 46, "/data": 91})
    assert {volume.path: volume.level for volume in reading.volumes} == {
        "/": "ok",
        "/data": "page",
    }
    monkeypatch.setenv("ONEX_LAB_DISK_WATERMARK_OVERLAY", str(_two_drives(tmp_path)))
    monkeypatch.setenv("ONEX_SETTINGS_STORE_KIND", "")
    monkeypatch.setattr(
        "omnimarket.handlers.node_overlay_reader._declared_store",
        lambda *_args, **_kwargs: None,
    )
    (line,) = read_paged_volumes("host-a", os.environ, tmp_path)
    assert line.startswith("/data has 91.0 GiB free, below the 92 GiB")


@pytest.mark.parametrize(("free", "level"), [(39, "page"), (40, "ok")])
def test_free_space_floor_system_drive_pages_under_its_own_floor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, free: int, level: str
) -> None:
    """The system drive's floor is the volume floor (40 here), never the host's 92: under it, it alarms."""
    reading = _read_drives(tmp_path, {"/": free, "/data": 500})
    assert reading.level == level
    assert {volume.path: volume.level for volume in reading.volumes}["/"] == level
    marks = [alarm for alarm in reading.disk_alarms if alarm.key == "mark:/"]
    lines = _served_two_drives(tmp_path, monkeypatch)
    if level == "ok":
        assert (marks, lines) == ([], ())
        return
    (mark,) = marks
    assert "/ on host-a has 39 GiB free, below the 40 GiB free space floor" in mark.text
    (line,) = lines
    assert line.startswith("/ has 39.0 GiB free, below the 40 GiB free space floor")
    assert "needs 1.0 GiB more free" in line
    assert "node_lab_disk_watermark_effect volume_floor.free_floor_gb" in line
    assert "lab_volume_floors" not in line


def test_free_space_floor_system_drive_page_line_names_its_own_floor(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    reading = _read_drives(tmp_path, {"/": 39, "/data": 500})
    monkeypatch.setattr(runtime_lab_disk_watermark, "_read", lambda *_args: reading)
    code = runtime_lab_disk_watermark.main(
        ["run", "--host", "host-a", "--overlay", str(_two_drives(tmp_path))]
    )
    assert code == 2
    assert capsys.readouterr().err.startswith(
        f"PAGE host-a: / {39 * GIB} bytes free, below the 40 GiB free space floor"
    )


def _served_two_drives(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[str, ...]:
    monkeypatch.setenv("ONEX_LAB_DISK_WATERMARK_OVERLAY", str(_two_drives(tmp_path)))
    monkeypatch.setenv("ONEX_SETTINGS_STORE_KIND", "")
    monkeypatch.setattr(
        "omnimarket.handlers.node_overlay_reader._declared_store",
        lambda *_args, **_kwargs: None,
    )
    return read_paged_volumes("host-a", os.environ, tmp_path)


def test_free_space_floor_growth_of_the_system_drive_pages_no_one(
    tmp_path: Path,
) -> None:
    """The system drive falls fast and its rate is read, with no hour to the floor and no page."""
    _read_drives(tmp_path, {"/": 60, "/data": 500}, hour=12, growth=True)
    reading = _read_drives(tmp_path, {"/": 55, "/data": 500}, hour=13, growth=True)
    (system,) = [item for item in reading.growth if item.path == "/"]
    assert system.free_gb_per_hour == pytest.approx(5.0)
    assert system.hours_to_floor is None
    assert reading.growth_paged is False


def test_free_space_floor_growth_still_pages_the_data_drive(tmp_path: Path) -> None:
    _read_drives(tmp_path, {"/": 500, "/data": 110}, hour=12, growth=True)
    reading = _read_drives(tmp_path, {"/": 500, "/data": 101}, hour=13, growth=True)
    (data,) = [item for item in reading.growth if item.path == "/data"]
    assert data.hours_to_floor == pytest.approx(1.0)
    assert reading.growth_paged is True


@pytest.mark.parametrize(("free", "rows"), [(55, ["growth:/"]), (35, [])])
def test_free_space_floor_alarm_projects_the_system_drive_to_its_own_floor(
    free: int, rows: list[str]
) -> None:
    volume = ModelVolumeReading_(
        path="/",
        total_bytes=1000 * GIB,
        free_bytes=free * GIB,
        used_percent=90.0,
        level="ok",
    )
    faults = volume_faults(
        "host-a",
        [volume],
        (datetime(2026, 12, 29, 11, 0, tzinfo=UTC), {"/": (free + 5) * GIB}),
        datetime(2026, 12, 29, 12, 0, tzinfo=UTC),
        72,
        "no folder",
        lambda path: 40.0 if path == "/" else 92.0,
    )
    assert [fault.key for fault in faults] == rows


@pytest.mark.parametrize(
    ("on_system", "status"), [(True, "success"), (False, "refused")]
)
def test_free_space_floor_installer_never_judges_a_root_on_the_system_drive(
    tmp_path: Path, on_system: bool, status: str
) -> None:
    host = Host(tmp_path)
    result = host.handler(
        volume=_free_bytes(GIB), system_drive=lambda _path: on_system
    ).handle(host.request())
    assert result.status == status, result.stderr


def test_free_space_floor_installer_tells_the_system_drive_by_its_device() -> None:
    assert handler_serve_units.on_system_drive(Path("/")) is True
    assert handler_serve_units.on_system_drive(Path("/dev")) is False


@pytest.mark.parametrize(
    ("data", "prefix"),
    [
        ((101, 91), f"PAGE host-a: /data {91 * GIB} bytes free"),
        ((111, 101), "PAGE-GROWTH host-a: /data loses"),
    ],
)
def test_free_space_floor_page_lines_name_the_data_drive(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    data: tuple[int, int],
    prefix: str,
) -> None:
    """The system drive holds less and reaches its floor sooner; the PAGE lines name the judged drive."""
    _read_drives(tmp_path, {"/": 46, "/data": data[0]}, hour=12, growth=True)
    reading = _read_drives(tmp_path, {"/": 41, "/data": data[1]}, hour=13, growth=True)
    monkeypatch.setattr(runtime_lab_disk_watermark, "_read", lambda *_args: reading)
    overlay = str(_two_drives(tmp_path, growth=True))
    code = runtime_lab_disk_watermark.main(
        ["run", "--host", "host-a", "--overlay", overlay, "--budget-seconds", "0"]
    )
    assert code == 2
    assert capsys.readouterr().err.startswith(prefix)


class _Appender:
    def __init__(self) -> None:
        self.rows: list[str] = []

    def append(self, rows: str, request_id: str) -> ModelAppendOutcome:
        self.rows.append(rows)
        return ModelAppendOutcome(status="accepted", message=request_id)


def test_free_space_floor_growth_row_of_the_system_drive_names_the_volume_floor(
    tmp_path: Path,
) -> None:
    """A day's fall of the system drive is projected to the store's 40 GiB, not to the host's 92."""
    appender = _Appender()
    for day, hour, root_free in ((28, 12, 70), (29, 13, 55)):
        handler = _watermark(tmp_path, 1000, 10, _floors(92))
        free = {"/": root_free, "/data": 500}
        handler.usage = lambda path, free=free: Usage(
            1000 * GIB, (1000 - free[path]) * GIB, free[path] * GIB
        )
        handler.now = lambda day=day, hour=hour: datetime(
            2026, 12, day, hour, 0, tzinfo=UTC
        )
        handler.inodes = lambda _path: InodeUsage(100, 90)
        handler.inode_appender = appender
        handler.handle(
            ModelLabDiskWatermarkRequest(
                host_name="host-a", overlay_file=str(_two_drives(tmp_path))
            )
        )
    assert "/ on host-a falls to its 40 GiB free space floor" in "".join(appender.rows)


# -- the settings command ------------------------------------------------------------------


async def test_free_space_floor_is_declared_settable_and_a_useless_value_is_refused() -> (
    None
):
    handler, bus, _ = build({})
    result = await handler.handle(
        _set_request([{"name": "host-a", "free_floor_gb": 120}])
    )
    _key, raw = bus.on(result.loaded_topic)[-1]
    document = json.loads(raw)["document"]
    stored = ModelVolumeFloorsOverlay.model_validate(document)
    assert stored.hosts[0].free_floor_gb == 120
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(_set_request([{"name": "host-a", "free_floor_gb": 0}]))


def _set_request(value: object) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {
            "overlay_id": "lab_volume_floors",
            "key": "hosts",
            "value": value,
            "actor": ACTOR,
        }
    )
