# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The daily disk verdict over every declared host's own reading file (OMN-28174).

Red when a volume passed its mark that day, when a host was not read (or not watched for the whole day), and when an
upkeep unit had no good run. An unread host never counts as good.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_lab_disk_watermark_effect.handlers import (
    daily_disk_verdict as verdict_module,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.handlers.daily_disk_verdict import (
    HandlerDailyDiskVerdict,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.handlers.handler_lab_disk_watermark import (
    HandlerLabDiskWatermark,
    Usage,
    load_daily_verdict,
    load_overlay,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.handlers.inode_alarm import (
    InodeUsage,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.models.model_daily_disk_verdict import (
    ModelDailyDiskVerdict,
    ModelDailyDiskVerdictRequest,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.models.model_lab_disk_watermark import (
    ModelLabDiskWatermarkRequest,
    ModelWatermarkHost,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.runtime_lab_disk_watermark import (
    main,
)

pytestmark = pytest.mark.unit

GIB = 1024**3
NOW = datetime(2026, 12, 22, 16, tzinfo=UTC)
HOSTS = ("pool-a", "pool-b", "pool-c", "pool-d")
UNIT = "onex-tmp-reaper.service"


def _stamp(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _overlay(tmp_path: Path, names: tuple[str, ...] = HOSTS) -> Path:
    path = tmp_path / "overlay.yaml"
    path.write_text(
        yaml.safe_dump(
            {
                "hosts": [
                    {
                        "name": name,
                        "scheduler": "systemd-user",
                        "reading_file": f"$HOME/state/{name}.json",
                        "admission_floor_gb": 5,
                        "volumes": [
                            {"path": "/", "warn_percent": 80, "page_percent": 90}
                        ],
                    }
                    for name in names
                ]
            }
        )
    )
    return path


def _reading(
    name: str,
    *,
    read_at: datetime = NOW - timedelta(minutes=2),
    watched_since: datetime = NOW - timedelta(days=3),
    used: float = 50.0,
    past_mark: tuple[tuple[str, datetime], ...] = (),
    upkeep: tuple[tuple[str, datetime | None], ...] = (
        (UNIT, NOW - timedelta(hours=1)),
    ),
) -> dict[str, object]:
    return {
        "host_name": name,
        "read_at": _stamp(read_at),
        "level": "page" if used >= 90 else "ok",
        "paged": used >= 90,
        "volumes": [
            {
                "path": "/",
                "total_bytes": 100 * GIB,
                "free_bytes": int((100 - used) * GIB),
                "used_percent": used,
                "warn_percent": 80,
                "page_percent": 90,
                "level": "page" if used >= 90 else "ok",
            }
        ],
        "reading_file": f"/state/{name}.json",
        "written": True,
        "day": {
            "host_name": name,
            "read_at": _stamp(read_at),
            "watched_since": _stamp(watched_since),
            "past_mark": [{"path": p, "at": _stamp(at)} for p, at in past_mark],
            "upkeep": [
                {"unit": u, "last_good_at": _stamp(at) if at else ""}
                for u, at in upkeep
            ],
        },
    }


def _verdict(
    tmp_path: Path, overrides: dict[str, object] | None = None
) -> ModelDailyDiskVerdict:
    """Every host healthy, except those named in ``overrides``: a body, raw text, or None for an unread host."""
    bodies: dict[str, object] = {name: _reading(name) for name in HOSTS}
    bodies.update(overrides or {})

    def read(row: ModelWatermarkHost, _local: bool) -> tuple[str, str]:
        body = bodies[row.name]
        if body is None:
            raise OSError("ssh: connect to host refused")
        if isinstance(body, str):
            return body, body
        assert isinstance(body, dict)
        reading = {key: value for key, value in body.items() if key != "day"}
        return json.dumps(reading), json.dumps(body.get("day"))

    return HandlerDailyDiskVerdict(read_reading=read, now=lambda: NOW).handle(
        ModelDailyDiskVerdictRequest(
            local_host="pool-a",
            hosts=load_overlay(str(_overlay(tmp_path))).hosts,
            declared=load_daily_verdict(),
        )
    )


def _reasons(verdict: ModelDailyDiskVerdict, name: str) -> str:
    return "; ".join(next(h for h in verdict.hosts if h.host_name == name).reasons)


def test_four_healthy_hosts_are_green(tmp_path: Path) -> None:
    verdict = _verdict(tmp_path)
    assert verdict.green is True
    assert [h.host_name for h in verdict.hosts] == list(HOSTS)
    assert all(h.read and h.reasons == () for h in verdict.hosts)


def test_an_unread_host_is_red_and_never_counts_as_good(tmp_path: Path) -> None:
    verdict = _verdict(tmp_path, {"pool-c": None})
    assert verdict.green is False
    unread = next(h for h in verdict.hosts if h.host_name == "pool-c")
    assert unread.read is False
    assert "not read" in _reasons(verdict, "pool-c")


@pytest.mark.parametrize(
    "body",
    [
        "",
        "not json",
        "[]",
        json.dumps(_reading("pool-b")),  # another host's file
        json.dumps(_reading("pool-c", read_at=NOW - timedelta(hours=2))),  # stale
        json.dumps(_reading("pool-c", read_at=NOW + timedelta(hours=2))),  # future
        json.dumps({k: v for k, v in _reading("pool-c").items() if k != "day"}),
        json.dumps({**_reading("pool-c"), "volumes": []}),
    ],
)
def test_a_file_that_does_not_read_the_host_is_red(tmp_path: Path, body: str) -> None:
    verdict = _verdict(tmp_path, {"pool-c": body})
    assert verdict.green is False
    assert next(h for h in verdict.hosts if h.host_name == "pool-c").read is False


def test_a_host_not_watched_for_the_whole_day_is_red(tmp_path: Path) -> None:
    body = _reading("pool-b", watched_since=NOW - timedelta(hours=3))
    verdict = _verdict(tmp_path, {"pool-b": body})
    assert verdict.green is False
    assert "whole day" in _reasons(verdict, "pool-b")


def test_a_volume_past_its_mark_earlier_that_day_is_red(tmp_path: Path) -> None:
    body = _reading("pool-b", past_mark=(("/", NOW - timedelta(hours=10)),))
    verdict = _verdict(tmp_path, {"pool-b": body})
    assert verdict.green is False
    assert "/ passed its mark" in _reasons(verdict, "pool-b")


def test_a_volume_past_its_mark_now_is_red(tmp_path: Path) -> None:
    verdict = _verdict(tmp_path, {"pool-d": _reading("pool-d", used=95.0)})
    assert verdict.green is False
    assert "/ passed its mark" in _reasons(verdict, "pool-d")


def test_a_pass_older_than_the_day_is_green(tmp_path: Path) -> None:
    body = _reading("pool-b", past_mark=(("/", NOW - timedelta(hours=30)),))
    assert _verdict(tmp_path, {"pool-b": body}).green is True


@pytest.mark.parametrize(
    "upkeep",
    [
        ((UNIT, None),),
        ((UNIT, NOW - timedelta(hours=30)),),
        (),
    ],
)
def test_an_upkeep_unit_with_no_good_run_is_red(
    tmp_path: Path, upkeep: tuple[tuple[str, datetime | None], ...]
) -> None:
    verdict = _verdict(tmp_path, {"pool-a": _reading("pool-a", upkeep=upkeep)})
    assert verdict.green is False
    assert "upkeep" in _reasons(verdict, "pool-a")


class _Clock:
    def __init__(self) -> None:
        self.at = NOW - timedelta(hours=2)
        self.used = 50
        self.runs: tuple[tuple[str, datetime | None], ...] = (
            (UNIT, NOW - timedelta(hours=3)),
        )

    def tick(self, tmp_path: Path, minutes: int = 5) -> dict[str, object]:
        self.at += timedelta(minutes=minutes)
        HandlerLabDiskWatermark(
            usage=lambda _p: Usage(100 * GIB, self.used * GIB, (100 - self.used) * GIB),
            now=lambda: self.at,
            home=tmp_path,
            inodes=lambda _p: InodeUsage(1_000_000, 900_000),
            cleanup_units=lambda: (),
            upkeep_runs=lambda: self.runs,
        ).handle(
            ModelLabDiskWatermarkRequest(
                host_name="pool-a", overlay_file=str(_overlay(tmp_path))
            )
        )
        text = (tmp_path / "state/pool-a.json").read_text(encoding="utf-8")
        body: dict[str, object] = json.loads(text)
        day = (tmp_path / "state/pool-a.json.day.json").read_text(encoding="utf-8")
        return {**body, "day": json.loads(day)}


def test_the_reading_file_keeps_the_day_after_the_volume_clears(
    tmp_path: Path,
) -> None:
    clock = _Clock()
    first = clock.tick(tmp_path)
    clock.used = 95
    paged = clock.tick(tmp_path)
    clock.used = 50
    clock.runs = ((UNIT, None),)  # a later run failed: the earlier good one is kept
    last = clock.tick(tmp_path)
    assert last["level"] == "ok"
    day = last["day"]
    assert isinstance(day, dict)
    assert day["watched_since"] == first["read_at"]
    assert day["past_mark"] == [{"path": "/", "at": paged["read_at"]}]
    assert day["upkeep"] == [
        {"unit": UNIT, "last_good_at": _stamp(NOW - timedelta(hours=3))}
    ]


def test_a_gap_in_the_readings_restarts_the_watch(tmp_path: Path) -> None:
    clock = _Clock()
    clock.tick(tmp_path)
    after = clock.tick(tmp_path, minutes=90)
    day = after["day"]
    assert isinstance(day, dict)
    assert day["watched_since"] == after["read_at"]


def test_the_verdict_command_exits_red_on_an_unread_host(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def unreachable(*_a: object, **_k: object) -> str:
        raise OSError("unreachable")

    monkeypatch.setattr(verdict_module, "read_host_reading", unreachable)
    code = main(["verdict", "--host", "pool-a", "--overlay", str(_overlay(tmp_path))])
    assert code == 2
    assert json.loads(capsys.readouterr().out)["green"] is False
