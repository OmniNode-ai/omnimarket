# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28592: second-start guards when the bounded reading can no longer see a claim."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_floor_fill_orchestrator.handlers.handler_floor_fill_work_queue import (
    HandlerFloorFillWorkQueue,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.store import (
    InMemoryFloorStateStore,
)
from omnimarket.nodes.node_lab_fill_temporal_effect import (
    runtime_lane_queue_fill as fill,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers import lane_queue
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.handler_queue_places import (
    HELD_TICKET,
    HandlerQueuePlaces,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.handler_record_reading import (
    read_line,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.lane_queue import (
    SECOND_HELD,
)
from tests.nodes.node_lab_fill_temporal_effect.complete_reading import plan_tick
from tests.nodes.node_lab_fill_temporal_effect.test_missing_claim_sends_nothing_twice_last_look import (
    _claim_at,
    _refused_start,
    _starts,
    _until_verified,
)
from tests.nodes.node_lab_fill_temporal_effect.test_missing_claim_sends_nothing_twice_reading_step import (
    _Pass,
    _row,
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


def _one_waiting_line(clock: list[datetime]) -> HandlerFloorFillWorkQueue:
    queue = HandlerFloorFillWorkQueue(
        store=InMemoryFloorStateStore(),
        now=lambda: clock[0],
        lease_ttl_seconds=600,
    )
    queue.enqueue_documents(
        lane_queue.read_lines(
            "q-a\tOMN-1\tomnimarket\tlab\t-\tfix q-a\\nticket-criteria: OMN-1"
            "\\n> AC1: c -- falsifier: f\\nproves: AC1\tsonnet\n"
        )
    )
    return queue


def test_missing_claim_sends_nothing_twice_when_a_reason_meets_a_later_send() -> None:
    clock = [datetime(2026, 12, 28, 4, 0, tzinfo=UTC)]
    queue = _one_waiting_line(clock)
    read_before = queue.row("q-a") or {}
    assert queue.lease("q-a", "run-1")
    assert queue.mark_started("q-a", "run-1")
    clock[0] += timedelta(seconds=601)
    HandlerQueuePlaces().say(queue, "run-2", "q-a", read_before, HELD_TICKET)
    row = queue.row("q-a") or {}
    assert (row["start"], row["send_no"]) == ("unresolved", 1)
    assert row["started_at"]
    assert row.get("reason") != HELD_TICKET


def test_missing_claim_sends_nothing_twice_and_still_says_why_on_an_unmoved_line() -> (
    None
):
    queue = _one_waiting_line([datetime(2026, 12, 28, 4, 0, tzinfo=UTC)])
    HandlerQueuePlaces().say(queue, "run-2", "q-a", queue.row("q-a") or {}, HELD_TICKET)
    assert (queue.row("q-a") or {})["reason"] == HELD_TICKET


def test_missing_claim_sends_nothing_twice_and_a_second_start_takes_no_ordinary_place() -> (
    None
):
    now = datetime(2026, 12, 28, 4, 0, tzinfo=UTC)
    queue = _one_waiting_line([now])
    queue.enqueue_documents(
        lane_queue.read_lines(
            "q-b\tOMN-2\tomnimarket\tlab\t-\tfix q-b\\npriority: P0\\nticket-criteria: OMN-2"
            "\\n> AC1: c -- falsifier: f\\nproves: AC1\tsonnet\n"
        )
    )
    read = queue._store.load("workqueue:lease:q-a")
    second = {"send_no": 1, "ground": "failed", "at": now.isoformat()}
    assert queue._write(
        "q-a",
        read.version,
        {
            "state": "released",
            "send_no": 1,
            "start": "failed",
            "started_at": (now - timedelta(hours=1)).isoformat(),
            "second": {**second, "code": 75, "said": "no-host"},
        },
    )
    bounds = lane_queue.ModelLaneQueueBounds(
        max_parallel=1,
        max_attempts=3,
        max_stop_answers_in_a_row=3,
        pool_host="lab",
        shortfall_percent=25,
        settle_seconds=900,
        claim_grace_seconds=900,
        claim_lookback_seconds=10800,
        max_restarts=1,
        ordinary_places=1,
    )
    plan = plan_tick(
        queue, placer="run-1", room=1, claimed=set(), now=now, bounds=bounds
    )
    assert plan.take == ("q-b",)


def test_missing_claim_sends_nothing_twice_and_a_resumed_second_start_fills_no_ordinary_place() -> (
    None
):
    now = datetime(2026, 12, 28, 4, 0, tzinfo=UTC)
    queue = _one_waiting_line([now])
    lines = (
        ("q-p0", 2, "\\npriority: P0"),
        ("q-first", 3, ""),
    )
    for lane, ticket, mark in lines:
        queue.enqueue_documents(
            lane_queue.read_lines(
                f"{lane}\tOMN-{ticket}\tomnimarket\tlab\t-\tfix {lane}{mark}"
                f"\\nticket-criteria: OMN-{ticket}\\n> AC1: c -- falsifier: f"
                "\\nproves: AC1\tsonnet\n"
            )
        )
    read = queue._store.load("workqueue:lease:q-a")
    second = {"send_no": 1, "ground": "failed", "at": now.isoformat()}
    assert queue._write(
        "q-a",
        read.version,
        {
            "state": "released",
            "send_no": 1,
            "start": "failed",
            "started_at": (now - timedelta(hours=1)).isoformat(),
            "second": {**second, "code": 75, "said": "no-host"},
        },
    )
    # The run holds the second start from before: its repeated plan resumes that lease.
    assert queue.lease("q-a", "run-1", send_no=1)
    bounds = lane_queue.ModelLaneQueueBounds(
        max_parallel=1,
        max_attempts=3,
        max_stop_answers_in_a_row=3,
        pool_host="lab",
        shortfall_percent=25,
        settle_seconds=900,
        claim_grace_seconds=900,
        claim_lookback_seconds=10800,
        max_restarts=1,
        ordinary_places=1,
    )
    plan = plan_tick(
        queue, placer="run-1", room=2, claimed=set(), now=now, bounds=bounds
    )
    assert plan.take == ("q-first", "q-a"), (
        f"the ordinary place went to no first start: {plan.take}"
    )


@pytest.mark.parametrize(("status", "code"), [("no-host", 75), ("mint-refused", 2)])
@pytest.mark.parametrize(("ticket", "starts"), [("OMN-1", 1), ("OMN-2", 0)])
def test_missing_claim_sends_nothing_twice_and_a_failed_start_of_another_ticket_is_no_proof(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    status: str,
    code: int,
    ticket: str,
    starts: int,
) -> None:
    world = _Pass(tmp_path, monkeypatch, capsys)
    sent_at = world.sent("q-a", 1, timedelta(hours=1))
    said = f" | ticket={ticket} | status={status} | host=none | exit={code}"
    world.reader.rows = [_row("STATUS", "q-a", sent_at + timedelta(seconds=30), said)]
    for _ in range(4):
        world.run()
    assert [lane for lane, _ in world.started].count("q-a") == starts, (
        f"a row of {ticket} decided the send of OMN-1: {world.started}"
    )


def test_missing_claim_sends_nothing_twice_and_the_last_look_takes_no_other_ticket(
    world: _Pass,
) -> None:
    sent_at = world.sent("q-a", 1, timedelta(hours=1))
    said = " | ticket=OMN-2 | status=no-host | host=none | exit=75"
    world.reader.rows = [_row("STATUS", "q-a", sent_at + timedelta(seconds=30), said)]
    found = read_line(
        world.queue,
        "q-a",
        sent_at,
        world.clock[0] + timedelta(seconds=300),
        config=fill.load_queue_config(str(world.tmp_path))["lane_rows"],
        environ={"ONEX_LEDGER_BUS_READ_COMMAND": "read"},
        now=lambda: world.clock[0],
    )
    assert found is not None, "the line was not read"
    assert not found.reading.proofs, f"proof of another ticket: {found.reading.proofs}"
