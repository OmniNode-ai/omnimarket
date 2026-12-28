# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28592: each thing the record can say that stops a second start, through the queue verbs.

A line proven to need a second start waits for room. A row then comes into the record, stamped no earlier than the
last second the reading of the line covers, and the plan no longer reaches it. The last look before the start has to
refuse on it. With no such row the line starts.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.store import (
    InMemoryFloorStateStore,
)
from omnimarket.nodes.node_lab_fill_temporal_effect import (
    runtime_lane_queue_fill as fill,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers import lane_queue
from tests.nodes.node_lab_fill_temporal_effect.test_lane_queue_fill import _terminal
from tests.nodes.node_lab_fill_temporal_effect.test_missing_claim_sends_nothing_twice_last_look import (
    _claim_at,
    _refused_start,
    _settings,
    _starts,
    _until_verified,
)
from tests.nodes.node_lab_fill_temporal_effect.test_missing_claim_sends_nothing_twice_reading_step import (
    _Pass,
    _row,
)

pytestmark = pytest.mark.unit

_NO_HOST = " | status=no-host | host=none | exit=75"
_OTHER_CODE = " | status=intake-refused | host=none | exit=2"


@pytest.fixture
def world(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> _Pass:
    return _Pass(tmp_path, monkeypatch, capsys)


def _past_the_lookback(world: _Pass) -> int:
    bounds = fill.load_queue_config(str(world.tmp_path))["bounds"]
    return int(bounds["claim_lookback_seconds"]) + 600


def _start_past_the_lookback(world: _Pass) -> None:
    """One pass with room again, past the lookback of the plan: only the last look can still read a row added before
    this. A later pass would judge what that look kept, so there is none."""
    _settings(world, 500)
    world.run(_past_the_lookback(world))


def _wait_for_room(world: _Pass) -> None:
    """Read at one second, so the reading covers the proof and no later one; then no room, and the line waits."""
    world.run(0)
    world.run(0)
    _settings(world, 0)
    world.run(0)
    assert world.started == []


def _done_end(at: datetime, run: str = "") -> dict[str, str]:
    named = f" | run={run}" if run else ""
    return _row("TERMINAL", "q-a", at, f"{named} | outcome=done")


def _late_rows(case: str, proof_at: datetime) -> list[dict[str, str]]:
    later = proof_at + timedelta(seconds=10)
    return {
        "nothing": [],
        "claim-at-the-proof": [_claim_at(proof_at)],
        "claim-after-the-proof": [_claim_at(later)],
        "end-after-the-proof": [_done_end(later)],
        "failure-after-the-proof": [_row("STATUS", "q-a", later, _NO_HOST)],
        "other-failure-at-the-proof": [_row("STATUS", "q-a", proof_at, _OTHER_CODE)],
        "other-run-ends-at-the-proof": [_done_end(proof_at, "other")],
    }[case]


@pytest.mark.parametrize(
    "case",
    [
        "nothing",
        "claim-at-the-proof",
        "claim-after-the-proof",
        "end-after-the-proof",
        "failure-after-the-proof",
        "other-failure-at-the-proof",
    ],
)
def test_missing_claim_sends_nothing_twice_after_a_failed_start_the_record_takes_back(
    world: _Pass, case: str
) -> None:
    world.sent("q-a", 1, timedelta(hours=1))
    proof_at = world.clock[0]
    world.reader.rows = [_row("STATUS", "q-a", proof_at, _NO_HOST)]
    _wait_for_room(world)
    assert world.row("q-a")["second"]["ground"] == "failed"
    world.reader.rows.extend(_late_rows(case, proof_at))
    _start_past_the_lookback(world)
    assert _starts(world) == (1 if case == "nothing" else 0)


@pytest.mark.parametrize(
    "case",
    [
        "nothing",
        "claim-at-the-proof",
        "claim-after-the-proof",
        "failure-after-the-proof",
        "other-run-ends-at-the-proof",
    ],
)
def test_missing_claim_sends_nothing_twice_after_a_crash_the_record_takes_back(
    world: _Pass, case: str
) -> None:
    world.sent("q-a", 1, timedelta(hours=1))
    proof_at = world.clock[0]
    # No claim before the end: one claim at its second still leaves the end counted.
    world.reader.rows = [_terminal(proof_at, "failed")]
    _wait_for_room(world)
    assert world.row("q-a")["second"]["ground"] == "end"
    world.reader.rows.extend(_late_rows(case, proof_at))
    _start_past_the_lookback(world)
    assert _starts(world) == (1 if case == "nothing" else 0)


@pytest.mark.parametrize(
    "case",
    [
        "nothing",
        "claim-after-the-proof",
        "end-after-the-proof",
        "other-failure-at-the-proof",
    ],
)
def test_missing_claim_sends_nothing_twice_after_the_runner_refused_the_second_start(
    world: _Pass, case: str
) -> None:
    _refused_start(world)
    _until_verified(world)
    answers = [(75, "NOT-PLACED exit=75")]

    def place(line: lane_queue.ModelLaneQueueLine) -> tuple[int, str]:
        world.started.append((line.lane, 0))
        return answers.pop(0) if answers else (0, f"PLACED lane={line.lane}")

    world.monkeypatch.setattr(fill, "runner_placer", lambda *_: place)
    world.run()
    assert world.row("q-a")["second"]["ground"] == "refused"
    # One second after the refused send, whose own second counts for nothing.
    world.reader.rows.extend(_late_rows(case, world.clock[0] + timedelta(seconds=1)))
    _start_past_the_lookback(world)
    assert _starts(world) == (2 if case == "nothing" else 1)


def test_missing_claim_sends_nothing_twice_on_a_failed_start_older_than_the_send(
    world: _Pass,
) -> None:
    sent_at = world.sent("q-a", 1, timedelta(hours=1))
    world.reader.rows = [
        _row("STATUS", "q-a", sent_at - timedelta(seconds=600), _NO_HOST)
    ]
    for _ in range(5):
        world.run()
    assert _starts(world) == 0


def test_missing_claim_sends_nothing_twice_keeps_a_job_started_that_ended_after_its_crash(
    world: _Pass,
) -> None:
    sent_at = world.sent("q-a", 1, timedelta(hours=1))
    world.reader.rows = [_terminal(sent_at + timedelta(seconds=60), "failed")]
    world.run(0)
    world.reader.rows.append(_done_end(sent_at + timedelta(seconds=90)))
    for _ in range(5):
        world.run()
    assert _starts(world) == 0
    assert world.row("q-a")["start"] == "started"


def test_missing_claim_sends_nothing_twice_and_waits_for_a_reading_that_reaches_the_proof(
    world: _Pass,
) -> None:
    world.sent("q-a", 1, timedelta(hours=1))
    world.run(0)
    world.reader.rows = [
        _row("STATUS", "q-a", world.clock[0] + timedelta(seconds=5), _NO_HOST)
    ]
    world.run()
    # The plan saw the failed start; what was stored of the line ends before it, so nothing is concluded yet.
    assert "second" not in world.row("q-a")
    for _ in range(4):
        world.run()
    assert _starts(world) == 1


def test_missing_claim_sends_nothing_twice_and_starts_again_inside_the_settle_time(
    world: _Pass,
) -> None:
    """A line put back for its second start is not held back as if its first send had just been made."""
    _refused_start(world, timedelta(seconds=60))
    for _ in range(3):
        world.run(0)
    assert _starts(world) == 1


def test_missing_claim_sends_nothing_twice_when_no_last_look_is_given(
    world: _Pass,
) -> None:
    """The launch step of the pass, given no way to take a last look, launches no second start."""
    _refused_start(world)
    _until_verified(world)
    world.clock[0] += timedelta(seconds=600)
    plan = world.plan()
    assert plan.take == ("q-a",)
    launched: list[str] = []
    bounds = fill.load_queue_config(str(world.tmp_path))["bounds"]
    result = lane_queue.launch_tick(
        plan,
        world.queue,
        lambda line: launched.append(line.lane) or (0, "PLACED"),
        lane_queue.ModelLaneQueueBounds.model_validate(
            {**bounds, "max_parallel": 1, "max_stop_answers_in_a_row": 3}
        ),
        start_by=world.clock[0] + timedelta(seconds=60),
        now=lambda: world.clock[0],
    )
    assert launched == []
    assert result.placements[0].reason == lane_queue.SECOND_UNREAD


class _SlowToKeep(InMemoryFloorStateStore):
    """The store takes ``slow`` to write what the last look read, as a slow store does."""

    def __init__(self) -> None:
        super().__init__()
        self.slow: tuple[list[datetime], timedelta] | None = None

    def compare_and_set(self, key: str, *args: Any) -> bool:
        kept = bool(super().compare_and_set(key, *args))
        if self.slow and key == "workqueue:reading:q-a" and "upto" in str(args[-1]):
            clock, by = self.slow
            clock[0] += by
            self.slow = None
        return kept


def test_missing_claim_sends_nothing_twice_when_the_last_look_ends_after_the_step(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    store = _SlowToKeep()
    world = _Pass(tmp_path, monkeypatch, capsys, store=store)
    _refused_start(world)
    _until_verified(world)
    world.clock[0] += timedelta(seconds=600)
    plan = world.plan()
    assert plan.take == ("q-a",)
    store.slow = (world.clock, timedelta(hours=1))
    capsys.readouterr()
    world.place(plan)
    answer = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert store.slow is None
    assert _starts(world) == 0
    assert answer["stopped_by"] == lane_queue.STOPPED_BY_DEADLINE
    # The line went back still waiting for a second start, so a claim read later keeps it from starting.
    world.reader.rows.append(_claim_at(world.clock[0]))
    world.run(_past_the_lookback(world))
    assert _starts(world) == 0


class _Refuses(InMemoryFloorStateStore):
    """Refuses the writes of the line's stored reading whose text holds ``refused``."""

    refused: str = ""

    def compare_and_set(self, key: str, *args: Any) -> bool:
        if (
            self.refused
            and key == "workqueue:reading:q-a"
            and self.refused in str(args[-1])
        ):
            return False
        return bool(super().compare_and_set(key, *args))


@pytest.mark.parametrize("write", ["the-rows", "the-mark"])
def test_missing_claim_sends_nothing_twice_when_the_last_look_cannot_keep_its_reading(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    write: str,
) -> None:
    store = _Refuses()
    world = _Pass(tmp_path, monkeypatch, capsys, store=store)
    _refused_start(world)
    _until_verified(world)
    world.clock[0] += timedelta(seconds=_past_the_lookback(world))
    plan = world.plan()
    assert plan.take == ("q-a",)
    if write == "the-rows":
        # A claim that the last look reads and cannot keep.
        world.reader.rows.append(_claim_at(world.clock[0]))
        store.refused = "CLAIM"
    else:
        store.refused = '"upto"'
    world.place(plan)
    assert _starts(world) == 0


@pytest.mark.parametrize("why", ["a-placer-holds-it", "put-back-once", "settled"])
def test_missing_claim_sends_nothing_twice_and_a_send_is_disposed_of_only_once(
    world: _Pass, why: str
) -> None:
    """The one write that puts a sent line back, or keeps a proof with it, is refused in each of these states."""
    world.add("q-a", 1)
    queue = world.queue
    assert queue.lease("q-a", "first")
    assert queue.mark_started("q-a", "first")
    proof = {"ground": "failed", "at": world.clock[0].isoformat(), "code": 75}
    if why == "put-back-once":
        assert queue.complete("q-a", "first")
        assert queue.dispose("q-a", 1, state=queue.state_released, reason="again")
    elif why == "settled":
        assert queue.complete("q-a", "first")
        assert queue.settle_start("q-a", 1, queue.start_failed)
    before = world.row("q-a")
    assert not queue.mark_second("q-a", 1, proof)
    assert not queue.dispose("q-a", 1, state=queue.state_released, reason="twice")
    assert world.row("q-a") == before
