# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28592: second-start guards when the bounded reading can no longer see a claim."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.store import (
    InMemoryFloorStateStore,
)
from omnimarket.nodes.node_lab_fill_temporal_effect import (
    runtime_lane_queue_fill as fill,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.lane_queue import (
    SECOND_HELD,
)
from tests.nodes.node_lab_fill_temporal_effect.test_missing_claim_sends_nothing_twice_last_look import (
    _claim_at,
    _refused_start,
    _starts,
    _until_verified,
)
from tests.nodes.node_lab_fill_temporal_effect.test_missing_claim_sends_nothing_twice_reading_step import (
    _Pass,
)

pytestmark = pytest.mark.unit


@pytest.fixture
def world(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> _Pass:
    return _Pass(tmp_path, monkeypatch, capsys)


def _upto(world: _Pass) -> datetime:
    return datetime.strptime(
        world.queue.readings(["q-a"])["q-a"]["upto"], "%Y-%m-%dT%H:%M:%SZ"
    ).replace(tzinfo=UTC)


def _lookback(world: _Pass) -> int:
    return int(
        fill.load_queue_config(str(world.tmp_path))["bounds"]["claim_lookback_seconds"]
    )


def test_missing_claim_sends_nothing_twice_for_a_claim_of_the_covered_second_that_arrives_late(
    world: _Pass,
) -> None:
    _refused_start(world)
    _until_verified(world)
    upto = _upto(world)
    world.reader.rows.append(_claim_at(upto))
    world.run(_lookback(world) + 600)
    assert _starts(world) == 0


class _KeepsTheLease(InMemoryFloorStateStore):
    """A store that can refuse the one write that takes a line back from a second start."""

    refuse: bool = False

    def compare_and_set(self, key: str, *args: Any) -> bool:
        if self.refuse and key == "workqueue:lease:q-a":
            row = json.loads(args[-1])
            if (row.get("state"), row.get("start")) == ("done", "unresolved"):
                return False
        return bool(super().compare_and_set(key, *args))


@pytest.mark.parametrize("taken_back", [True, False])
def test_missing_claim_sends_nothing_twice_when_the_last_look_says_no(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    taken_back: bool,
) -> None:
    store = _KeepsTheLease()
    world = _Pass(tmp_path, monkeypatch, capsys, store=store)
    _refused_start(world)
    _until_verified(world)
    world.reader.rows.append(_claim_at(_upto(world)))
    store.refuse = not taken_back
    world.clock[0] += timedelta(seconds=_lookback(world) + 600)
    plan = world.plan()
    assert "q-a" in plan.take
    world.place(plan)
    assert _starts(world) == 0, "a job whose last look says no must not start"
    if taken_back:
        answer = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
        entry = next(
            placement
            for placement in answer["placements"]
            if placement["lane"] == "q-a"
        )
        assert entry["outcome"] == "release"
        assert entry["reason"] == SECOND_HELD
