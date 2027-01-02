# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A queue line marked ``priority: P0`` goes before every line not so marked, and a pass names each one it left unplaced."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Event

import pytest

from omnimarket.models.lane_settlement import ModelLaneSettlement
from omnimarket.nodes.node_floor_fill_orchestrator.handlers.handler_floor_fill_work_queue import (
    HandlerFloorFillWorkQueue,
    lease_next,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.store import (
    InMemoryFloorStateStore,
)
from omnimarket.nodes.node_lab_fill_temporal_effect import runtime_lane_queue_fill
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers import lane_queue
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.handler_queue_places import (
    HandlerQueuePlaces,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_lane_queue_limits import (
    ModelLaneQueueLimits,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.runtime_lane_queue_fill import (
    SETTINGS_KEY,
    LaneQueueInputError,
    ModelLaneRows,
)
from omnimarket.nodes.node_lane_fill_tick_effect.runtime_fill_tick import main

pytestmark = pytest.mark.unit

T0 = datetime(2026, 12, 22, 3, 0, tzinfo=UTC)
BOUNDS = lane_queue.ModelLaneQueueBounds(
    max_parallel=1,
    max_attempts=3,
    max_stop_answers_in_a_row=3,
    pool_host="lab",
    shortfall_percent=25,
    settle_seconds=900,
    claim_grace_seconds=900,
    claim_lookback_seconds=10800,
    max_restarts=1,
)
P0 = "\\npriority: P0"


def _line(lane: str, ticket: int, mark: str = "", model: str = "sonnet") -> str:
    brief = f"fix {lane}{mark}\\nticket-criteria: OMN-{ticket}\\n> AC1: c -- falsifier: f\\nproves: AC1"
    return f"{lane}\tOMN-{ticket}\tomnimarket\tlab\t-\t{brief}\t{model}\n"


#: Loaded in this order: the two marked lines come last.
QUEUE = (
    _line("q-a", 1)
    + _line("q-b", 2)
    + _line("q-c", 3)
    + _line("q-urgent", 4, P0)
    + _line("q-urgent-2", 5, P0)
)


def _queue(
    text: str = QUEUE, now: Callable[[], datetime] = lambda: T0
) -> HandlerFloorFillWorkQueue:
    queue = HandlerFloorFillWorkQueue(
        store=InMemoryFloorStateStore(), now=now, lease_ttl_seconds=600
    )
    queue.enqueue_documents(lane_queue.read_lines(text))
    return queue


def _plan(queue: HandlerFloorFillWorkQueue, room: int) -> lane_queue.ModelLaneQueuePlan:
    return lane_queue.plan_tick(
        queue,
        placer="run-1",
        room=room,
        claimed=set(),
        now=T0,
        bounds=BOUNDS,
        places=HandlerQueuePlaces(),
    )


def _launch(
    queue: HandlerFloorFillWorkQueue,
    plan: lane_queue.ModelLaneQueuePlan,
    *,
    answer: tuple[int, str] | None = None,
    start_by: datetime = T0 + timedelta(days=1),
) -> tuple[lane_queue.ModelLaneQueueLaunch, list[str]]:
    sent: list[str] = []

    def place(line: lane_queue.ModelLaneQueueLine) -> tuple[int, str]:
        sent.append(line.lane)
        return answer or (0, f"PLACED lane={line.lane}")

    launched = lane_queue.launch_tick(
        plan, queue, place, BOUNDS, start_by=start_by, now=lambda: T0
    )
    return launched, sent


def test_pending_lists_marked_lines_first_and_keeps_load_order_within_each() -> None:
    assert _queue().pending() == ("q-urgent", "q-urgent-2", "q-a", "q-b", "q-c")


def test_lease_next_wins_the_marked_line_first() -> None:
    assert lease_next(_queue(), "p", 1) == ("q-urgent",)


@pytest.mark.parametrize(
    "document",
    [
        _line("q-x", 9, "\\n  Priority: p0  "),
        _line("q-x", 9, "").replace("proves: AC1", "proves: AC1\\npriority: P0"),
    ],
)
def test_the_mark_is_a_line_of_its_own_anywhere_in_the_brief(document: str) -> None:
    queue = _queue(_line("q-a", 1) + document)
    assert queue.pending() == ("q-x", "q-a")


@pytest.mark.parametrize(
    "mark",
    [
        "\\npriority: P1 extra",
        "\\nthe priority: P0 is named in a sentence",
        "\\n> priority: P0",
        "\\n\\nPrevious end of this lane: blocker: x\\npriority: P0",
    ],
)
def test_text_that_only_mentions_the_mark_does_not_carry_it(mark: str) -> None:
    queue = _queue(_line("q-a", 1) + _line("q-x", 9, mark))
    assert queue.pending() == ("q-a", "q-x")


def test_a_pass_takes_and_starts_marked_lines_before_every_other() -> None:
    queue = _queue()
    plan = _plan(queue, room=3)
    assert plan.take == ("q-urgent", "q-urgent-2", "q-a")
    launched, sent = _launch(queue, plan)
    assert sent == ["q-urgent", "q-urgent-2", "q-a"]
    assert launched.p0_unplaced == ()


def test_a_marked_line_wins_the_ticket_it_shares_with_an_earlier_line() -> None:
    queue = _queue(_line("q-a", 1) + _line("q-urgent", 1, P0))
    assert _plan(queue, room=2).take == ("q-urgent",)


def test_a_pass_with_no_room_names_each_marked_line_and_why() -> None:
    queue = _queue()
    launched, sent = _launch(queue, _plan(queue, room=0))
    assert sent == []
    assert [p.lane for p in launched.p0_unplaced] == ["q-urgent", "q-urgent-2"]
    assert all("room 0" in p.reason for p in launched.p0_unplaced)


def test_a_marked_line_still_waiting_on_a_delay_is_named_with_its_refusal() -> None:
    queue = _queue()
    assert queue.lease("q-urgent", "other")
    assert queue.release("q-urgent", "other", "REFUSED SITE-X", delay_seconds=600)
    launched, _ = _launch(queue, _plan(queue, room=5))
    assert [(p.lane, p.reason) for p in launched.p0_unplaced] == [
        ("q-urgent", "REFUSED SITE-X")
    ]


def test_a_marked_line_the_placement_refused_is_named_with_the_refusal() -> None:
    queue = _queue(_line("q-urgent", 4, P0))
    plan = _plan(queue, room=1)
    said = "REFUSED lane-kind rule 3: no falsifier"
    launched, _ = _launch(queue, plan, answer=(2, said))
    (left,) = launched.p0_unplaced
    assert left.lane == "q-urgent"
    assert "lane-kind rule 3" in left.reason


def test_a_marked_line_the_run_had_no_time_for_is_named() -> None:
    queue = _queue()
    launched, sent = _launch(
        queue, _plan(queue, room=2), start_by=T0 - timedelta(seconds=1)
    )
    assert sent == []
    assert [(p.lane, p.reason) for p in launched.p0_unplaced] == [
        ("q-urgent", lane_queue.RUN_OUT_OF_TIME),
        ("q-urgent-2", lane_queue.RUN_OUT_OF_TIME),
    ]


class _Pass:
    """One CronJob pass over a queue, the ledger read and the runner replaced by fakes."""

    def __init__(
        self, tmp_path: Path, *, running: int = 0, unreadable: bool = False
    ) -> None:
        self.state = tmp_path / "state"
        self.state.mkdir()
        self.store = InMemoryFloorStateStore()
        self.queue = HandlerFloorFillWorkQueue(
            store=self.store, now=lambda: T0, lease_ttl_seconds=600
        )
        self.queue.enqueue_documents(lane_queue.read_lines(QUEUE))
        self.queue.put_document(
            SETTINGS_KEY,
            lane_queue.ModelLaneQueueSettings(
                max_running_lanes=40,
                runner="/opt/runner.py",
                place_flags=("--flag",),
                secret_folder="/folder",
                secret_names=(),
            ).model_dump_json(),
        )
        self._running = running
        self._unreadable = unreadable

    def run(self, ceiling: int = 40) -> int:
        def lanes(since: datetime, until: datetime, /) -> ModelLaneRows:
            if self._unreadable:
                raise LaneQueueInputError("lane-rows: exit=1 refused")
            names = frozenset(f"r{i}" for i in range(self._running))
            return ModelLaneRows(claimed=names, running=names)

        def settle(rows: ModelLaneRows, /) -> ModelLaneSettlement:
            return ModelLaneSettlement(live=len(rows.running), running=rows.running)

        def placer(settings: lane_queue.ModelLaneQueueSettings, /) -> lane_queue.Placer:
            return lambda line: (0, f"PLACED lane={line.lane}")

        return main(
            [
                "--state-dir",
                str(self.state),
                "--plans-today-dir",
                str(self.state),
                "--min-lanes",
                "30",
                "--max-lanes",
                str(ceiling),
            ],
            store=self.store,
            environ={},
            read_lanes=lanes,
            settle_lanes=settle,
            make_placer=placer,
            now=lambda: T0,
        )


def test_the_pass_line_names_a_marked_line_it_left_unplaced(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # One placement at a time. With more, a second line may start while the first is still in
    # flight and pass the room, so whether it stays unplaced hangs on thread timing.
    monkeypatch.setattr(
        runtime_lane_queue_fill,
        "read_queue_limits",
        lambda *_args, **_kwargs: ModelLaneQueueLimits(max_parallel=1),
    )
    run = _Pass(tmp_path, running=29)
    assert run.run(ceiling=30) == 0
    out = capsys.readouterr().out
    assert "lanes=q-urgent" in out
    # The pass leases past its room, so the second marked line is taken and given back once the room is placed.
    assert f"P0-UNPLACED q-urgent-2: {lane_queue.RUN_FULL}" in out


def test_a_refused_pass_names_the_marked_lines_it_left_unplaced(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run = _Pass(tmp_path, unreadable=True)
    assert run.run() == 69
    out = capsys.readouterr().out
    assert "P0-UNPLACED q-urgent: lanes-unreadable: lane-rows: exit=1 refused" in out
    assert "P0-UNPLACED q-urgent-2: lanes-unreadable" in out


def test_numeric_rank_before_age_with_fifo_ties_and_no_rank_last() -> None:
    queue = _queue(
        _line("q-old", 1)
        + _line("q-ten", 2, "\\npriority: P10")
        + _line("q-two", 3, "\\npriority: P2")
        + _line("q-first", 4, "\\npriority: P1")
        + _line("q-next", 5, "\\n  Priority: p1  ")
        + _line("q-top", 6, P0)
        + _line("q-new", 7)
    )
    order = ("q-top", "q-first", "q-next", "q-two", "q-ten", "q-old", "q-new")
    assert queue.pending() == order
    assert not queue.is_p0("q-first")
    assert queue.lease("q-ten", "run-1")
    plan = _plan(queue, room=len(order))
    assert plan.take == order
    assert plan.start_groups == (
        ("q-top",),
        ("q-first", "q-next"),
        ("q-two",),
        ("q-ten",),
        ("q-old", "q-new"),
    )
    assert plan.p0_taken == ("q-top",)
    assert _launch(queue, plan)[1] == list(order)


def test_an_unavailable_p0_does_not_block_the_free_line() -> None:
    queue = _queue(_line("q-free", 1) + _line("q-wait", 2, P0))
    assert queue.lease("q-wait", "other")
    assert queue.release("q-wait", "other", "waiting", delay_seconds=600)
    plan = _plan(queue, room=1)
    assert plan.take == ("q-free",)
    assert plan.p0_taken == ()
    assert _launch(queue, plan)[1] == ["q-free"]


@pytest.mark.parametrize(
    ("urgent_host", "ordinary_host"),
    [
        ("lab", "lab"),
        ("worker-a", "worker-a"),
        ("lab", "worker-a"),
        ("worker-a", "lab"),
    ],
)
def test_parallel_launch_cannot_spend_a_p0_place_on_an_unranked_line(
    urgent_host: str, ordinary_host: str
) -> None:
    queue = _queue(
        _line("q-old", 1).replace("\tlab\t", f"\t{ordinary_host}\t")
        + _line("q-top", 2, P0).replace("\tlab\t", f"\t{urgent_host}\t")
    )
    # The scheduled tick leases past its floor and may start workers up to its ceiling.
    plan = _plan(queue, room=2)
    assert plan.take == ("q-top", "q-old")
    ordinary_started = Event()
    sent: list[str] = []

    def place(line: lane_queue.ModelLaneQueueLine) -> tuple[int, str]:
        sent.append(line.lane)
        if line.lane == "q-top":
            ordinary_started.wait(timeout=0.25)
        else:
            ordinary_started.set()
        return 0, "PLACED"

    launched = lane_queue.launch_tick(
        plan,
        queue,
        place,
        BOUNDS.model_copy(update={"max_parallel": 2}),
        start_by=T0 + timedelta(days=1),
        now=lambda: T0,
        fill=1,
        limit=2,
    )
    assert sent == ["q-top"]
    assert launched.placed == 1
    assert queue.pending() == ("q-old",)
    assert (queue.row("q-old") or {})["attempts"] == 0


def test_pinned_full_host_leaves_another_host_free_and_p0_first_next_pass() -> None:
    queue = _queue(
        _line("q-old", 1).replace("\tlab\t", "\tworker-b\t")
        + _line("q-top", 2, P0).replace("\tlab\t", "\tworker-a\t")
    )
    sent: list[str] = []

    def place(line: lane_queue.ModelLaneQueueLine) -> tuple[int, str]:
        sent.append(line.host)
        return (75, "no-host") if line.host == "worker-a" else (0, "PLACED")

    launched = lane_queue.launch_tick(
        _plan(queue, room=2),
        queue,
        place,
        BOUNDS,
        start_by=T0 + timedelta(days=1),
        now=lambda: T0,
        fill=1,
    )
    assert sent == ["worker-a", "worker-b"]
    assert [p.lane for p in launched.p0_unplaced] == ["q-top"]
    assert (queue.row("q-top") or {})["attempts"] == 0
    queue.enqueue_documents(lane_queue.read_lines(_line("q-later", 3, P0)))
    assert _plan(queue, room=1).take == ("q-top",)


def test_a_saved_plan_from_before_rank_groups_still_starts_p0_first() -> None:
    queue = _queue(_line("q-old", 1) + _line("q-top", 2, P0))
    saved = _plan(queue, room=2).model_dump(exclude={"start_groups"})
    saved["take"] = ("q-old", "q-top")
    plan = lane_queue.ModelLaneQueuePlan.model_validate(saved)
    assert _launch(queue, plan)[1] == ["q-top", "q-old"]


def test_the_final_take_excludes_a_line_held_after_planning() -> None:
    queue = _queue(_line("q-free", 1) + _line("q-held", 2, P0))
    plan = _plan(queue, room=2)
    assert queue.release("q-held", plan.placer, "no test place", counted=False)
    reduced = plan.model_copy(update={"take": ("q-free",), "leased": 1, "p0_taken": ()})
    launched, sent = _launch(queue, reduced)
    assert sent == ["q-free"]
    assert [p.lane for p in launched.placements] == ["q-free"]


def test_bare_keys_and_ended_work_do_not_change_declared_ranks() -> None:
    queue = _queue(
        _line("q-cited", 1, "\\n\\nPrevious end of this lane: x\\npriority: P0")
        + _line("q-closed", 2, P0)
        + _line("q-one", 3, "\\npriority: P1")
    )
    assert queue.enqueue(["bare"]) == 1
    assert queue.lease("q-closed", "earlier")
    assert queue.complete("q-closed", "earlier")
    assert queue.pending() == ("q-one", "q-cited", "bare")
    assert queue.pending({"bare": {}, "q-one": {}}) == ("q-one", "bare")


def test_priority_history_and_repeated_marks_keep_the_highest_declared_rank() -> None:
    queue = _queue(
        _line("q-one", 1, "\\npriority: P1")
        + _line("q-top", 2, "\\npriority: P2\\npriority: P0")
        + _line("q-quoted", 3, "\\n> priority: P0")
    )
    assert queue.pending() == ("q-top", "q-one", "q-quoted")
    assert queue.is_p0("q-top")


def test_only_p0_is_reported_when_retries_are_exhausted() -> None:
    queue = _queue(_line("q-top", 1, P0) + _line("q-old", 2))
    _launch(queue, _plan(queue, room=2))
    plan = lane_queue.plan_tick(
        queue,
        placer="run-2",
        room=2,
        claimed=set(),
        now=T0 + timedelta(seconds=BOUNDS.claim_grace_seconds + 1),
        bounds=BOUNDS.model_copy(update={"max_restarts": 0}),
        places=HandlerQueuePlaces(),
    )
    assert plan.gave_up == ("q-top", "q-old")
    assert [p.lane for p in plan.p0_unplaced] == ["q-top"]


def test_a_claimed_p0_no_longer_counts_as_pending_or_unplaced() -> None:
    queue = _queue(_line("q-free", 1) + _line("q-taken", 2, P0))
    plan = lane_queue.plan_tick(
        queue,
        placer="run-1",
        room=1,
        claimed={"q-taken"},
        now=T0,
        bounds=BOUNDS,
        places=HandlerQueuePlaces(),
    )
    assert plan.already_claimed == ("q-taken",)
    assert plan.take == ("q-free",)
    assert plan.pending == 1
    assert plan.p0_unplaced == ()
