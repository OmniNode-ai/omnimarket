# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A volume past its disk mark refuses only the units that write to it (OMN-28167, AC130).

Read on 2026-12-29: one pool host's marked volume held no folder a test unit writes, and neither did the other's, yet
both hosts refused every test unit. The host now says, beside its page mark, whether a unit's folders are all on other
volumes; placement refuses the unit only when they are not, or when the unit needs a service that writes elsewhere.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from importlib.resources import files
from pathlib import Path

import pytest
import yaml

from omnimarket.models.model_host_capacity_advertisement import (
    ModelHostCapacityAdvertisement,
)
from omnimarket.models.overlay_keys import ModelLabHostRow, ModelLabHostsTable
from omnimarket.nodes.node_lab_disk_watermark_effect.handlers import (
    handler_lab_disk_watermark,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.handlers.handler_lab_disk_watermark import (
    HandlerLabDiskWatermark,
    Usage,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.models.model_lab_disk_watermark import (
    ModelLabDiskWatermarkRequest,
)
from omnimarket.nodes.node_lab_placement_compute.handlers import HandlerLabPoolPlace
from omnimarket.nodes.node_lab_placement_compute.models import (
    EnumPlacementDecision,
    EnumRefusalReason,
    ModelLabPoolPlaceRequest,
    ModelPlacement,
)
from omnimarket.nodes.node_lab_work_unit_effect.handlers import (
    handler_host_capacity_advertise_effect as advertise_module,
)
from omnimarket.nodes.node_lab_work_unit_effect.handlers.handler_host_capacity_advertise_effect import (
    HandlerHostCapacityAdvertiseEffect,
)
from omnimarket.nodes.node_lab_work_unit_effect.models.model_lab_work_unit import (
    ModelHostCapacityProbeRequest,
)
from omnimarket.nodes.node_lab_work_unit_effect.protocols.local_host_reader import (
    DISK_WATERMARK_PAGE_TOOL,
    HostReading,
)

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("lab_admit_limits")]

NOW = datetime(2026, 12, 29, 4, 0, 0, tzinfo=UTC)
GIB = 1024**3


@pytest.fixture(autouse=True)
def _stored_floor(monkeypatch: pytest.MonkeyPatch) -> None:
    """The host's stored free space floor (OMN-28167): these volumes are 100 GiB, paged from 80 percent used."""
    monkeypatch.setattr(
        handler_lab_disk_watermark.HandlerLabDiskWatermark,
        "_floor_gb",
        lambda _self, _host: 20.5,
    )


#: Written out, not imported: the placement test must run, and fail, at the merge base.
SPARE = "disk-watermark-spare:docker,claude,claude-login,code_draft"
_CACHE_VARIABLES = (
    "XDG_CACHE_HOME",
    "XDG_DATA_HOME",
    "XDG_STATE_HOME",
    "UV_CACHE_DIR",
    "UV_PYTHON_INSTALL_DIR",
    "PRE_COMMIT_HOME",
)


class _Reader:
    def read(self, tools: list[str]) -> HostReading:
        return HostReading(
            cores=8,
            load1=0.5,
            mem_available_bytes=40 * GIB,
            tools=("git", "docker", "claude", "claude-login"),
        )


def _place(
    ad: ModelHostCapacityAdvertisement,
    *,
    kind: str = "test",
    need_tools: tuple[str, ...] = (),
) -> ModelPlacement:
    table = ModelLabHostsTable(hosts=(ModelLabHostRow(name="pool-a", target="pool-a"),))
    return HandlerLabPoolPlace(environ={}).handle(
        ModelLabPoolPlaceRequest(
            advertisements=(
                ad.model_copy(update={"advertised_at": NOW - timedelta(seconds=1)}),
            ),
            evaluated_at=NOW,
            table=table,
            kind=kind,
            need_tools=need_tools,
        )
    )


def _paged_ad(*extra: str) -> ModelHostCapacityAdvertisement:
    return ModelHostCapacityAdvertisement(
        host_name="pool-a",
        cores=8,
        load1=0.5,
        mem_available_bytes=40 * GIB,
        tools=["git", "docker", "claude-login", DISK_WATERMARK_PAGE_TOOL, *extra],
        advertised_at=NOW,
        cadence_seconds=10,
    )


def _spared(ad: ModelHostCapacityAdvertisement) -> bool:
    return any(tool.startswith("disk-watermark-spare:") for tool in ad.tools)


@pytest.fixture
def host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Two declared volumes, ``work`` and ``data``, and a home on neither's mark."""
    for name in ("work", "data", "home"):
        (tmp_path / name).mkdir()
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    for name in _CACHE_VARIABLES:
        monkeypatch.delenv(name, raising=False)
    overlay = tmp_path / "overlay.yaml"
    overlay.write_text(
        yaml.safe_dump(
            {
                "hosts": [
                    {
                        "name": "pool-a",
                        "scheduler": "systemd-user",
                        "reading_file": f"{tmp_path}/pool-a.json",
                        "admission_floor_gb": 10,
                        "volumes": [
                            {
                                "path": str(tmp_path / name),
                                "warn_percent": 70,
                                "page_percent": 80,
                            }
                            for name in ("work", "data")
                        ],
                    }
                ]
            }
        )
    )
    monkeypatch.setenv("ONEX_LAB_DISK_WATERMARK_OVERLAY", str(overlay))
    return tmp_path


def _mark(host: Path, *paged: str) -> None:
    """Take a real watermark reading in which the named volumes are 85 percent used."""

    def usage(path: str) -> Usage:
        used = 85 if Path(path).name in paged else 50
        return Usage(100 * GIB, used * GIB, (100 - used) * GIB)

    HandlerLabDiskWatermark(
        usage=usage,
        now=lambda: NOW,
        home=host,
        environ={},
        cleanup_units=lambda: (),
        mounts=lambda: "",
    ).handle(
        ModelLabDiskWatermarkRequest(
            host_name="pool-a", overlay_file=str(host / "overlay.yaml")
        )
    )


def _device_of(host: Path) -> Callable[[Path], int | None]:
    """One device per volume folder; everything else, the home and /tmp included, is on the ``work`` device."""

    def device(path: Path) -> int | None:
        return 2 if path.is_relative_to(host / "data") else 1

    return device


def _advertise(
    host: Path,
    *,
    work_root: Path | None,
    device_of: Callable[[Path], int | None] | None = None,
) -> ModelHostCapacityAdvertisement:
    handler = HandlerHostCapacityAdvertiseEffect(
        reader=_Reader(),
        now=lambda: NOW,
        work_root=lambda: work_root,
        device_of=device_of or _device_of(host),
    )
    return handler.handle(
        ModelHostCapacityProbeRequest(
            host_name="pool-a",
            tools=[],
            running_units=0,
            max_units=2,
            cadence_seconds=10,
        )
    )


def test_a_test_unit_is_placed_on_a_host_whose_marked_volume_it_does_not_write() -> (
    None
):
    placement = _place(_paged_ad(SPARE))
    assert placement.decision is EnumPlacementDecision.PLACED, placement.describe()


def test_golden_chain_the_marked_volume_holds_no_unit_folder_so_the_unit_is_placed(
    host: Path,
) -> None:
    _mark(host, "data")
    ad = _advertise(host, work_root=host / "work" / "lab-run")
    assert DISK_WATERMARK_PAGE_TOOL in ad.tools
    assert SPARE in ad.tools
    assert _place(ad).decision is EnumPlacementDecision.PLACED


def test_error_chain_the_marked_volume_holds_the_work_root_so_the_unit_is_refused(
    host: Path,
) -> None:
    _mark(host, "data")
    ad = _advertise(host, work_root=host / "data" / "lab-run")
    assert not _spared(ad)
    placement = _place(ad)
    assert placement.refusal is EnumRefusalReason.DISK_WATERMARK
    assert str(host / "data") in placement.verdicts[0].reason


@pytest.mark.parametrize("variable", _CACHE_VARIABLES)
def test_a_cache_folder_on_the_marked_volume_still_refuses(
    host: Path, monkeypatch: pytest.MonkeyPatch, variable: str
) -> None:
    _mark(host, "data")
    monkeypatch.setenv(variable, str(host / "data" / "cache"))
    ad = _advertise(host, work_root=host / "work" / "lab-run")
    assert not _spared(ad)


def test_a_home_on_the_marked_volume_still_refuses(
    host: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mark(host, "data")
    monkeypatch.setenv("HOME", str(host / "data" / "home"))
    ad = _advertise(host, work_root=host / "work" / "lab-run")
    assert not _spared(ad)


def test_a_work_subfolder_linked_onto_the_marked_volume_still_refuses(
    host: Path,
) -> None:
    """The bare repositories of a work root can sit on another volume than the root."""
    _mark(host, "data")
    root = host / "work" / "lab-run"

    def device(path: Path) -> int | None:
        return 2 if path == root / "repos" or path == host / "data" else 1

    assert not _spared(_advertise(host, work_root=root, device_of=device))


def test_a_volume_that_cannot_be_read_still_refuses(host: Path) -> None:
    _mark(host, "data")

    def device(path: Path) -> int | None:
        return None if path == host / "data" else 1

    ad = _advertise(host, work_root=host / "work" / "lab-run", device_of=device)
    assert not _spared(ad)


@pytest.mark.parametrize(
    "lines",
    [
        (),
        ("disk-watermark-volume:a volume is full",),
        ("disk-watermark-volume:data has 1 GiB free",),
    ],
)
def test_a_page_mark_that_names_no_mount_still_refuses(
    host: Path, lines: tuple[str, ...]
) -> None:
    handler = HandlerHostCapacityAdvertiseEffect(
        reader=_Reader(),
        now=lambda: NOW,
        watermark=lambda _name: (DISK_WATERMARK_PAGE_TOOL, *lines),
        work_root=lambda: host / "work" / "lab-run",
        device_of=_device_of(host),
    )
    ad = handler.handle(
        ModelHostCapacityProbeRequest(
            host_name="pool-a",
            tools=[],
            running_units=0,
            max_units=2,
            cadence_seconds=10,
        )
    )
    assert not _spared(ad)


def test_an_advertiser_that_runs_no_unit_says_nothing_about_unit_volumes(
    host: Path,
) -> None:
    _mark(host, "data")
    assert not _spared(_advertise(host, work_root=None))


def test_a_host_under_its_mark_advertises_neither(host: Path) -> None:
    _mark(host)
    ad = _advertise(host, work_root=host / "work" / "lab-run")
    assert DISK_WATERMARK_PAGE_TOOL not in ad.tools
    assert not _spared(ad)


@pytest.mark.parametrize(
    ("kind", "need_tools"),
    [
        ("test", ("docker",)),
        ("test", ("claude",)),
        ("other", ("claude-login",)),
        ("code_draft", ()),
    ],
)
def test_a_unit_that_writes_outside_its_folders_is_refused_as_before(
    kind: str, need_tools: tuple[str, ...]
) -> None:
    placement = _place(_paged_ad(SPARE), kind=kind, need_tools=need_tools)
    assert placement.decision is EnumPlacementDecision.REFUSED
    assert placement.verdicts[0].reason.startswith("disk watermark:")


def test_a_host_that_says_nothing_about_unit_volumes_takes_no_unit() -> None:
    """An older serve process: the whole host is refused, as before."""
    assert _place(_paged_ad()).decision is EnumPlacementDecision.REFUSED


@pytest.mark.parametrize(
    ("option", "expected"),
    [
        (["--work-root", "{root}"], True),
        (["--work-root={root}"], True),
        ([], False),
        (["--work-root", ""], False),
    ],
)
def test_the_serve_process_reads_the_work_root_it_was_started_with(
    host: Path, monkeypatch: pytest.MonkeyPatch, option: list[str], expected: bool
) -> None:
    """``serve`` builds the advertiser with no argument, so the default must find the root; with none it says nothing."""
    _mark(host, "data")
    root = str(host / "work" / "lab-run")
    monkeypatch.setattr(
        sys, "argv", ["cli.py", "serve", *(w.format(root=root) for w in option)]
    )
    handler = HandlerHostCapacityAdvertiseEffect(
        reader=_Reader(), now=lambda: NOW, device_of=_device_of(host)
    )
    ad = handler.handle(
        ModelHostCapacityProbeRequest(
            host_name="pool-a",
            tools=[],
            running_units=0,
            max_units=2,
            cadence_seconds=10,
        )
    )
    assert _spared(ad) is expected


def test_the_installed_serve_unit_starts_serve_with_its_work_root() -> None:
    unit = (
        files("omnimarket.nodes.node_host_installer_serve_units")
        / "templates"
        / "serve.service.tmpl"
    ).read_text(encoding="utf-8")
    assert '--work-root "$LAB_WORK_ROOT"' in unit


def real_device_of(path: Path) -> int | None:
    """The handler's own reader, looked up when called: the file must still import at the merge base."""
    return advertise_module._device_of(path)


def test_real_device_of_reads_a_folder_and_its_unmade_child(tmp_path: Path) -> None:
    folder = tmp_path / "folder"
    folder.mkdir()
    assert real_device_of(folder) == os.stat(folder).st_dev
    assert real_device_of(folder / "not-made") == os.stat(folder).st_dev


def test_real_device_of_gives_two_folders_on_one_device_the_same_number(
    tmp_path: Path,
) -> None:
    first = tmp_path / "first"
    second = tmp_path / "second"
    first.mkdir()
    second.mkdir()
    assert real_device_of(first) == os.stat(tmp_path).st_dev
    assert real_device_of(second) == os.stat(tmp_path).st_dev


def test_real_device_of_reads_none_for_an_unreadable_folder_and_below_it(
    tmp_path: Path,
) -> None:
    loop = tmp_path / "loop"
    loop.symlink_to(loop)
    assert real_device_of(loop) is None
    assert real_device_of(loop / "child") is None


def _advertise_with_real_device(
    host: Path, *, mount: str
) -> ModelHostCapacityAdvertisement:
    handler = HandlerHostCapacityAdvertiseEffect(
        reader=_Reader(),
        now=lambda: NOW,
        work_root=lambda: host / "work" / "lab-run",
        watermark=lambda _name: (
            DISK_WATERMARK_PAGE_TOOL,
            f"disk-watermark-volume:{mount} has 1 GiB free",
        ),
    )
    return handler.handle(
        ModelHostCapacityProbeRequest(
            host_name="pool-a",
            tools=[],
            running_units=0,
            max_units=2,
            cadence_seconds=10,
        )
    )


def test_real_device_a_marked_volume_on_another_device_spares(host: Path) -> None:
    assert real_device_of(Path("/dev")) != real_device_of(host)
    ad = _advertise_with_real_device(host, mount="/dev")
    assert SPARE in ad.tools


def test_real_device_a_marked_volume_holding_the_unit_folders_does_not_spare(
    host: Path,
) -> None:
    ad = _advertise_with_real_device(host, mount=str(host / "data"))
    assert not _spared(ad)


def test_real_device_an_unreadable_home_does_not_spare(
    host: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    loop = host / "loop"
    loop.symlink_to(loop)
    monkeypatch.setenv("HOME", str(loop))
    ad = _advertise_with_real_device(host, mount="/dev")
    assert not _spared(ad)
