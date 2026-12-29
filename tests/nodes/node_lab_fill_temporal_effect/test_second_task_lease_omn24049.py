# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A second task on a ticket is leased as its own task, not held by the ticket (OMN-24049).

A line declares it with ``own-pr=new`` and ``different-task-from=<lane>``, each on a line of its own. A task is the
ticket with the sites the line declares. A line without both marks keeps one lane per ticket.
"""

from __future__ import annotations

from collections.abc import Collection

import pytest

from omnimarket.nodes.node_floor_fill_orchestrator.handlers.handler_floor_fill_work_queue import (
    HandlerFloorFillWorkQueue,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers import lane_queue
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.handler_queue_places import (
    HandlerQueuePlaces,
)
from tests.nodes.node_lab_fill_temporal_effect.test_second_lane_lease_omn24049 import (
    _BRIEF,
    T0,
    _line,
    _queue,
)

pytestmark = pytest.mark.unit

_NEW = "own-pr=new"
_OTHER = "different-task-from=q-first"


def _task(lane: str, path: str, *marks: str) -> str:
    brief = "\\n".join(
        (_BRIEF.format(n=lane), f"fix-site: omnimarket@dev:{path}", *marks)
    )
    return _line(lane, brief)


def _marked(lane: str, path: str = "src/b.py") -> str:
    return _task(lane, path, _NEW, _OTHER)


def _plan(
    queue: HandlerFloorFillWorkQueue,
    busy_tickets: Collection[str] = (),
    claimed: Collection[str] = (),
) -> lane_queue.ModelLaneQueuePlan:
    return lane_queue.plan_tick(
        queue,
        placer="run-1",
        room=6,
        claimed=set(claimed),
        now=T0,
        bounds=lane_queue.ModelLaneQueueBounds(
            shortfall_percent=25,
            max_parallel=2,
            max_attempts=3,
            max_stop_answers_in_a_row=3,
            pool_host="lab",
            settle_seconds=900,
            claim_grace_seconds=900,
            claim_lookback_seconds=10800,
            max_restarts=1,
        ),
        busy_tickets=busy_tickets,
        places=HandlerQueuePlaces(),
    )


def test_a_second_task_is_leased_while_another_lane_holds_its_ticket() -> None:
    assert _plan(_queue(_marked("q-2")), {"OMN-1"}).take == ("q-2",)


def test_a_second_task_is_leased_beside_a_queued_first_task() -> None:
    queue = _queue(_task("q-first", "src/a.py"), _marked("q-2"))
    assert _plan(queue).take == ("q-first", "q-2")


@pytest.mark.parametrize(
    "marks",
    [
        (),
        (_NEW,),
        (_OTHER,),
        ("```", _NEW, _OTHER, "```"),
        (f"> {_NEW}", f"> {_OTHER}"),
        (f"the cells {_NEW} and {_OTHER} are new",),
    ],
    ids=["none", "own-pr-only", "different-only", "fenced", "quoted", "in-a-sentence"],
)
def test_a_line_without_both_marks_keeps_one_lane_per_ticket(
    marks: tuple[str, ...],
) -> None:
    assert _plan(_queue(_task("q-2", "src/b.py", *marks)), {"OMN-1"}).take == ()


def test_two_queued_lines_of_one_task_are_never_both_taken() -> None:
    assert _plan(_queue(_marked("q-a"), _marked("q-b"))).take == ("q-a",)


def test_a_line_on_its_way_holds_another_line_of_its_task() -> None:
    queue = _queue(_marked("q-a"))
    assert queue.lease("q-a", "old-run")
    assert queue.mark_started("q-a", "old-run")
    queue.enqueue_documents(lane_queue.read_lines(_marked("q-b")))
    assert _plan(queue).take == ()


def test_a_claimed_line_holds_its_task_while_a_lane_holds_the_ticket() -> None:
    queue = _queue(_marked("q-a"))
    assert _plan(queue, {"OMN-1"}).take == ("q-a",)
    assert queue.complete("q-a", "run-1")
    queue.enqueue_documents(
        lane_queue.read_lines(_marked("q-b") + _marked("q-c", "src/c.py"))
    )
    assert _plan(queue, {"OMN-1"}, claimed={"q-a"}).take == ("q-c",)


def test_a_taken_second_task_still_holds_the_ticket_of_an_ordinary_line() -> None:
    queue = _queue(_marked("q-2"), _task("q-o", "src/o.py"))
    assert _plan(queue).take == ("q-2",)


def test_a_waiting_p0_line_says_its_task_holds_it() -> None:
    first, second = (
        line.replace("fix ", "priority: P0\\nfix ", 1)
        for line in (_marked("q-a"), _marked("q-b"))
    )
    plan = _plan(_queue(first, second))
    assert [(u.lane, u.reason) for u in plan.p0_unplaced] == [
        ("q-b", "not taken: another line of its task holds it, or took its lease")
    ]
