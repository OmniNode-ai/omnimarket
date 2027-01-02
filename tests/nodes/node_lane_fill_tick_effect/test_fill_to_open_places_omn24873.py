# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The filler counts to the open places under the ceiling, not to the floor."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_lane_fill_tick_effect import runtime_fill_tick
from omnimarket.nodes.node_lane_fill_tick_effect.handlers.handler_lane_fill_tick import (
    HandlerLaneFillTick,
)
from omnimarket.nodes.node_lane_fill_tick_effect.models.model_floor_backfill import (
    ModelFloorBackfillRequest,
)
from omnimarket.nodes.node_lane_fill_tick_effect.runtime_fill_tick import main
from tests.nodes.node_lane_fill_tick_effect.test_floor_topup_omn28003 import (
    LATER,
    _Rows,
)
from tests.nodes.node_lane_fill_tick_effect.test_lane_fill_tick import (
    T0,
    _Lab,
    _one_at_a_time,
    _settings,
)

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(("running", "places"), [(29, 11), (35, 5), (40, 0)])
def test_the_room_is_the_open_places(tmp_path: Path, running: int, places: int) -> None:
    """A dry run reads the room before the queue's worker count bounds what can start in time."""
    lab = _Lab(tmp_path, settings=_settings(ceiling=40), running=running)
    code = main(
        [
            "--state-dir",
            str(lab.state),
            "--plans-today-dir",
            str(lab.plans),
            "--min-lanes",
            "30",
            "--max-lanes",
            "40",
            "--dry-run",
        ],
        store=lab.store,
        environ={},
        read_lanes=lab._read_lanes,
        settle_lanes=lab._settle_lanes,
        make_placer=lab._make_placer,
        now=lambda: T0,
    )
    assert code == 0
    assert lab.kept()["room"] == places


def _unbounded_capacity(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(HandlerLaneFillTick, "_placeable", lambda _self: (1000, 1000.0))


def _capture_unfilled(
    monkeypatch: pytest.MonkeyPatch, captured: list[ModelFloorBackfillRequest]
) -> None:
    original = runtime_fill_tick.carry_umbrella_tickets

    def wrapper(queue: Any, keep: Any) -> Any:
        inner = original(queue, keep)

        def recording(reading: ModelFloorBackfillRequest) -> Any:
            captured.append(reading)
            return inner(reading)

        return recording

    monkeypatch.setattr(runtime_fill_tick, "carry_umbrella_tickets", wrapper)


def test_the_room_is_the_open_places_and_unfilled_is_zero_above_the_floor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _one_at_a_time(monkeypatch)
    _unbounded_capacity(monkeypatch)
    captured: list[ModelFloorBackfillRequest] = []
    _capture_unfilled(monkeypatch, captured)
    lab = _Lab(tmp_path, settings=_settings(ceiling=20), running=10)
    lab.refuse = {"q-1", "q-2", "q-3"}
    assert lab.run(floor=5, ceiling=20) == 0
    assert lab.kept()["room"] == 10
    assert lab.kept()["placed"] == 0
    assert captured[-1].unfilled == 0


def test_the_room_is_the_open_places_and_unfilled_counts_the_ended_lanes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _one_at_a_time(monkeypatch)
    _unbounded_capacity(monkeypatch)
    captured: list[ModelFloorBackfillRequest] = []
    _capture_unfilled(monkeypatch, captured)
    lab = _Rows(tmp_path)
    lab.live = ("a", "b", "c")
    lab.tick(T0, floor=3, ceiling=3)
    lab.ended = {n: T0 + timedelta(minutes=4) for n in ("d", "e")}
    lab.refuse = {"q-1", "q-2", "q-3"}
    kept = lab.tick(LATER, floor=3, ceiling=8)
    assert (kept["ended"], kept["room"], kept["placed"]) == (2, 5, 0)
    assert captured[-1].unfilled == 2
