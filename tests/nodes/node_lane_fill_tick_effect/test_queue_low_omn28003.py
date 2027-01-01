# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The fill pass warns while work is still left (OMN-28003 AC15).

QUEUE-EMPTY prints only once nothing is left to send. A pass whose stored lines cover less than the declared warning
time of placements (``queue_low_seconds`` of the ``lane_queue_limits`` record) prints QUEUE-LOW first. Every test runs
``main``, so the stored setting reaches the handler the way the CronJob carries it.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta
from importlib import resources
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from omnimarket.models.lane_settlement import ModelOpenClaim
from omnimarket.nodes.node_floor_fill_orchestrator.handlers.handler_floor_fill_work_queue import (
    HandlerFloorFillWorkQueue,
)
from omnimarket.nodes.node_lab_fill_temporal_effect import runtime_lane_queue_fill
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_lane_queue_limits import (
    ModelLaneQueueLimits,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.runtime_lane_queue_fill import (
    ModelLaneRows,
)
from omnimarket.nodes.node_lane_fill_tick_effect import runtime_fill_tick
from omnimarket.nodes.node_lane_fill_tick_effect.models.model_lane_fill_tick import (
    ModelQueueLow,
)
from tests.helpers.operating_limits import QUEUE_ROOM_LIMITS
from tests.nodes.node_lane_fill_tick_effect.test_floor_backfill import (
    T0 as FLOOR_T0,
)
from tests.nodes.node_lane_fill_tick_effect.test_floor_backfill import (
    _issue,
)
from tests.nodes.node_lane_fill_tick_effect.test_floor_backfill import (
    _Lab as _FloorLab,
)
from tests.nodes.node_lane_fill_tick_effect.test_lane_fill_tick import (
    T0,
    _Lab,
    _settings,
)

pytestmark = pytest.mark.unit


class _Claimed(_Lab):
    """A pass whose ledger read holds one remote CLAIM for each of ``ages`` (minutes before the pass)."""

    def __init__(
        self, tmp_path: Path, ages: tuple[int, ...], *, running: int, probes: int = 0
    ) -> None:
        super().__init__(tmp_path, settings=_settings(), running=running)
        names = [f"sent-{i}" for i in range(len(ages))]
        names += [f"install-probe-{i}" for i in range(probes)]
        self._claims = tuple(
            ModelOpenClaim(
                lane=name,
                at=T0 - timedelta(minutes=age),
                host="h",
                run=f"rlane-{name}",
                ticket="OMN-9",
            )
            for name, age in zip(names, ages + (5,) * probes, strict=True)
        )

    def _read_lanes(self, since: datetime, until: datetime, /) -> ModelLaneRows:
        return super()._read_lanes(since, until)._replace(remote_claims=self._claims)


class _ClaimedUnderFloor(_FloorLab):
    """A pass under the floor with nothing queued, one remote CLAIM five minutes old and a snapshot to derive from."""

    def _read_lanes(self, since: datetime, until: datetime, /) -> ModelLaneRows:
        claim = ModelOpenClaim(
            lane="sent-0",
            at=FLOOR_T0 - timedelta(minutes=5),
            host="h",
            run="rlane-sent-0",
            ticket="OMN-9",
        )
        return super()._read_lanes(since, until)._replace(remote_claims=(claim,))


def _limits(monkeypatch: pytest.MonkeyPatch, queue_low_seconds: int | None) -> None:
    def read(
        overlay_id: str, environ: Mapping[str, str], store: Any = None
    ) -> ModelLaneQueueLimits:
        return ModelLaneQueueLimits(max_parallel=1, queue_low_seconds=queue_low_seconds)

    monkeypatch.setattr(runtime_lane_queue_fill, "read_queue_limits", read)


def test_queue_low_prints_while_lines_are_still_stored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """At the floor, 3 lines wait and 5 lanes were placed in the last hour; one an hour old and two older do not count."""
    _limits(monkeypatch, 3600)
    lab = _Claimed(tmp_path, (1, 10, 20, 30, 50, 60, 70, 90), running=30)
    assert lab.run() == 0
    out = capsys.readouterr().out
    assert "QUEUE-LOW stored=3 placements=5 seconds=3600" in out
    assert "QUEUE-EMPTY" not in out
    assert lab.kept()["queue_low"] == {
        "stored": 3,
        "placements": 5,
        "seconds": 3600,
    }


def test_queue_low_is_silent_when_the_stored_lines_cover_the_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _limits(monkeypatch, 3600)
    lab = _Claimed(tmp_path, (1, 10, 20), running=30)
    assert lab.run() == 0
    assert "QUEUE-LOW" not in capsys.readouterr().out
    assert lab.kept()["queue_low"] is None


def test_queue_low_counts_this_passs_own_placements(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """One lane of room: this pass places a line, leaving 2 stored against 2 earlier placements and its own."""
    _limits(monkeypatch, 3600)
    lab = _Claimed(tmp_path, (10, 20), running=29)
    assert lab.run() == 0
    assert "QUEUE-LOW stored=2 placements=3 seconds=3600" in capsys.readouterr().out


def test_queue_low_leaves_out_the_lanes_that_are_no_workers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _limits(monkeypatch, 3600)
    lab = _Claimed(tmp_path, (1, 10, 20), running=30, probes=4)
    assert lab.run() == 0
    assert "QUEUE-LOW" not in capsys.readouterr().out


def test_queue_low_is_off_while_the_store_holds_no_warning_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _limits(monkeypatch, None)
    lab = _Claimed(tmp_path, (1, 10, 20, 30, 50), running=30)
    assert lab.run() == 0
    assert "QUEUE-LOW" not in capsys.readouterr().out


def test_queue_low_counts_the_lines_the_floor_step_stores(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Nothing is stored against 1 placement until the floor step stores 2 lines, which cover it."""
    _limits(monkeypatch, 3600)
    lab = _ClaimedUnderFloor(tmp_path, [_issue(9001), _issue(9002)])
    assert lab.run() == 0
    out = capsys.readouterr().out
    assert "BACKFILL stored=2" in out
    assert "QUEUE-LOW" not in out
    assert lab.kept()["queue_low"] is None


def test_queue_low_cuts_the_warning_time_to_the_lane_rows_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The lane rows reach 10800 s back, so a stored warning time of a day is printed as that."""
    _limits(monkeypatch, 86400)
    lab = _Claimed(tmp_path, (1, 10, 20, 30, 50), running=30)
    assert lab.run() == 0
    assert "QUEUE-LOW stored=3 placements=5 seconds=10800" in capsys.readouterr().out


@pytest.mark.parametrize("held", [None, 900])
def test_queue_low_time_goes_beside_the_two_bounds_and_nothing_else_does(
    monkeypatch: pytest.MonkeyPatch, held: int | None
) -> None:
    _limits(monkeypatch, held)
    config = runtime_lane_queue_fill.load_queue_config(".")
    assert runtime_lane_queue_fill.with_store_limits(config, {}) == {
        **config,
        "bounds": {**config["bounds"], **QUEUE_ROOM_LIMITS, "max_parallel": 1},
        "lane_rows": {
            **config["lane_rows"],
            "running_life_seconds": QUEUE_ROOM_LIMITS["running_life_seconds"],
        },
        "lane_bounds": {
            "min_lanes": None,
            "max_lanes": None,
            "queue_low_seconds": held,
        },
    }


def test_queue_low_time_is_at_least_one_second() -> None:
    assert ModelLaneQueueLimits(max_parallel=1).queue_low_seconds is None
    least = ModelLaneQueueLimits(max_parallel=1, queue_low_seconds=1)
    assert least.queue_low_seconds == 1
    with pytest.raises(ValidationError):
        ModelLaneQueueLimits(max_parallel=1, queue_low_seconds=0)


def test_queue_low_time_is_set_as_one_key_of_the_limits_record() -> None:
    contract = yaml.safe_load(
        resources.files("omnimarket.nodes.node_overlay_setting_set_effect")
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )
    # Beside the keys the record had, none of them replaced.
    assert [
        entry["key"]
        for entry in contract["settable_settings"]
        if entry["overlay_id"] == "lane_queue_limits"
    ] == [
        "max_parallel",
        "min_lanes",
        "max_lanes",
        "queue_low_seconds",
        "ordinary_places",
    ]
    model = f"{ModelLaneQueueLimits.__module__}:{ModelLaneQueueLimits.__name__}"
    assert [
        entry
        for entry in contract["settable_settings"]
        if "queue_low_seconds" in (entry.get("key"), entry.get("path"))
    ] == [
        {
            "overlay_id": "lane_queue_limits",
            "loader_asserted": False,
            "key": "queue_low_seconds",
            "path": "queue_low_seconds",
            "document_model": model,
            "first_document": {},
        }
    ]


def test_queue_low_warning_holds_only_counts_that_can_be() -> None:
    least = ModelQueueLow(stored=0, placements=1, seconds=1)
    assert (least.stored, least.placements, least.seconds) == (0, 1, 1)
    for wrong in ({"stored": -1}, {"placements": 0}, {"seconds": 0}, {"other": 1}):
        with pytest.raises(ValidationError):
            ModelQueueLow(**{**least.model_dump(), **wrong})
    with pytest.raises(ValidationError):
        least.stored = 2


def test_queue_low_is_silent_when_the_stored_lines_cannot_be_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The store fails the one read after the floor step: the pass still prints FILL, and no warning."""
    _limits(monkeypatch, 3600)
    failing: list[bool] = []
    pending = HandlerFloorFillWorkQueue.pending
    stage_writer = runtime_fill_tick.stage_writer

    def arming_stage_writer(*args: Any) -> Any:
        write = stage_writer(*args)

        def stage(text: str) -> None:
            write(text)
            if text.startswith("backfill-done"):
                failing.append(True)

        return stage

    def read(queue: HandlerFloorFillWorkQueue, *rows: Any) -> Any:
        if failing:
            failing.clear()
            raise RuntimeError("store read refused")
        return pending(queue, *rows)

    monkeypatch.setattr(runtime_fill_tick, "stage_writer", arming_stage_writer)
    monkeypatch.setattr(HandlerFloorFillWorkQueue, "pending", read)
    lab = _Claimed(tmp_path, (1, 10, 20, 30, 50), running=30)
    assert lab.run() == 0
    captured = capsys.readouterr()
    assert captured.out.startswith("FILL running=30")
    assert "QUEUE-LOW" not in captured.out
    assert "STORED-UNREAD RuntimeError: store read refused" in captured.err
