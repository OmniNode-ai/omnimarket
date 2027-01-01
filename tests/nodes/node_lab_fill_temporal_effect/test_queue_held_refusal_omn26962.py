# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A line refused because another lane holds its ticket or change costs nothing and goes with the next pass (OMN-26962)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from pathlib import Path

import pytest

from omnimarket.nodes.node_floor_fill_orchestrator.handlers.handler_floor_fill_work_queue import (
    HandlerFloorFillWorkQueue,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.store import (
    InMemoryFloorStateStore,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers import lane_queue
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.handler_queue_places import (
    HandlerQueuePlaces,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.placement_verdict import (
    REASON_CHARS,
    judge,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_queue_places import (
    ModelQueuePlacesRequest,
)
from tests.nodes.node_lab_fill_temporal_effect import (
    test_runner_refusal_settles_line as host,
)
from tests.nodes.node_lab_fill_temporal_effect.test_lane_queue_fill import (
    BOUNDS,
    QUEUE,
    _Lab,
)

pytestmark = pytest.mark.unit

# The two shapes of the runner's refusal: by ticket, and by the pull request the line continues.
HELD_TICKET = (
    "REFUSED OMN-1 is held by lane other on host h1 (live CLAIM 2026-12-14T19:59:00Z, "
    "last row 1 min ago, no TERMINAL since); send that lane one MSG, wait for its TERMINAL"
)
HELD_CHANGE = (
    "REFUSED omnimarket#7 (fix) is held by lane other; continues-pr never lifts a pull "
    "request a live lane holds: send that lane one MSG or wait for its TERMINAL"
)
HELD = pytest.mark.parametrize("held", [HELD_TICKET, HELD_CHANGE], ids=["ticket", "pr"])


def _spend_all_but_one(lab: _Lab) -> None:
    for attempt in range(BOUNDS.max_attempts - 1):
        assert lab.queue.lease("q-a", f"earlier-{attempt}")
        assert lab.queue.release("q-a", f"earlier-{attempt}", "an earlier try")


@HELD
def test_a_held_refusal_on_the_last_attempt_is_not_counted(held: str) -> None:
    verdict = judge("b", "-", 3, held, attempts=2, max_attempts=3)
    assert (verdict.action, verdict.counted, verdict.delay_seconds) == (
        "release",
        False,
        0,
    )
    assert not verdict.stops_run
    assert verdict.reason == held


@HELD
def test_a_held_line_is_leased_by_the_first_pass_after_the_holder_ends(
    held: str,
) -> None:
    lab = _Lab()
    _spend_all_but_one(lab)
    assert lab.launch(lab.plan("run-1", room=1), lambda _line: (3, held)) == {
        "q-a": "release"
    }
    row = lab.queue.row("q-a") or {}
    assert (row["state"], row["attempts"]) == ("released", BOUNDS.max_attempts - 1)

    # The holder has ended: the very next pass, one second later, takes the line and places it.
    lab.now += timedelta(seconds=1)
    plan = lab.plan("run-2", room=1)
    # It keeps its rank; the line behind it is leased beside it and gets no place.
    assert plan.take[0] == "q-a"
    assert lab.launch(plan)["q-a"] == "placed"
    assert lab.sent == ["q-a"]


def test_a_line_held_pass_after_pass_is_never_retired() -> None:
    lab = _Lab()
    for run in range(BOUNDS.max_attempts * 3):
        plan = lab.plan(f"run-{run}", room=1)
        assert lab.launch(plan, lambda _line: (3, HELD_TICKET))["q-a"] == "release"
        lab.now += timedelta(seconds=600)
    row = lab.queue.row("q-a") or {}
    assert (row["state"], row["attempts"]) == ("released", 0)


def _read_host_refusal(lab: _Lab, output: str) -> None:
    assert lab.launch(lab.plan("run-1", room=1)) == {"q-a": "placed"}
    lab.claimed.discard("q-a")
    lab.now += timedelta(seconds=60)
    lane_queue.plan_tick(
        lab.queue,
        placer="run-2",
        room=0,
        claimed=lab.claimed,
        now=lab.now,
        bounds=BOUNDS,
        places=HandlerQueuePlaces(),
        runner_refused={"q-a": (lab.now, 3, output)},
    )


@HELD
def test_a_held_refusal_read_from_the_host_spends_no_send(held: str) -> None:
    lab = _Lab()
    _spend_all_but_one(lab)
    _read_host_refusal(lab, held)
    row = lab.queue.row("q-a") or {}
    assert row["reason"] == held
    assert (row["state"], row["attempts"], row.get("restarts", 0)) == (
        "released",
        BOUNDS.max_attempts - 1,
        0,
    )
    lab.now += timedelta(seconds=1)
    lab.sent.clear()
    assert lab.launch(lab.plan("run-3", room=1))["q-a"] == "placed"
    assert lab.sent == ["q-a"]


def test_a_hold_with_a_repair_preserves_the_repair_and_the_last_attempt() -> None:
    output = HELD_TICKET + "\nREFUSED brief names open pull request omnimarket#7"
    verdict = judge("b", "-", 3, output, attempts=2, max_attempts=3)
    assert verdict.brief == "b\ncites-pr=omnimarket#7"
    assert verdict.reason.startswith("repaired: ")
    assert (verdict.action, verdict.counted, verdict.delay_seconds) == (
        "release",
        False,
        0,
    )


def test_only_a_runner_refusal_for_a_hold_is_exempt() -> None:
    output = "REFUSED stale: a row\nOMN-1 is held by lane other"
    lab = _Lab()
    _read_host_refusal(lab, output)
    row = lab.queue.row("q-a") or {}
    assert (row["attempts"], row["restarts"]) == (1, 1)
    assert judge("b", "-", 3, output, attempts=2, max_attempts=3).action == "refuse"


def test_an_ordinary_repair_still_spends_an_attempt() -> None:
    output = "REFUSED brief names open pull request omnimarket#7"
    verdict = judge("b", "-", 3, output, attempts=0, max_attempts=3)
    assert verdict.action == "release"
    assert verdict.counted
    assert verdict.brief == "b\ncites-pr=omnimarket#7"


def test_only_a_newer_host_hold_can_reopen_a_placement(tmp_path: Path) -> None:
    lab = host._Lab()
    sent = lab.now
    lab.now += timedelta(minutes=2)
    cells = (
        f"status=refused | host=none | exit=3 | detached lane q-a ended; {HELD_CHANGE}"
    )
    old = host._lanes(tmp_path, sent, cells)
    assert lab.plan("run-2", old).take == ()
    assert lab.row()["state"] == "done"

    current = host._lanes(tmp_path, sent + timedelta(minutes=1), cells)
    assert lab.plan("run-3", current).take == ("q-a",)
    row = lab.row()
    assert (row["state"], row["attempts"], row["restarts"]) == ("leased", 0, 0)
    assert lab.told == []


def _one_held_one_free() -> _Lab:
    """A queue of two lines of different tickets: q-a ranks first, q-c after it."""
    lab = _Lab()
    lab.queue = HandlerFloorFillWorkQueue(
        store=InMemoryFloorStateStore(),
        now=lambda: lab.now,
        lease_ttl_seconds=600,
    )
    lines = [line for line in QUEUE.splitlines() if line.startswith(("q-a\t", "q-c\t"))]
    lab.queue.enqueue_documents(lane_queue.read_lines("\n".join(lines) + "\n"))
    return lab


def _q_a_is_held(
    lab: _Lab,
) -> Callable[[lane_queue.ModelLaneQueueLine], tuple[int, str]]:
    def place(line: lane_queue.ModelLaneQueueLine) -> tuple[int, str]:
        if line.lane == "q-a":
            return 3, HELD_TICKET
        lab.claimed.add(line.lane)
        return 0, f"PLACED lane={line.lane}"

    return place


@HELD
def test_a_held_line_uses_up_no_place_and_the_free_line_goes_by_the_second_pass(
    held: str,
) -> None:
    lab = _one_held_one_free()

    def place(line: lane_queue.ModelLaneQueueLine) -> tuple[int, str]:
        return (3, held) if line.lane == "q-a" else _q_a_is_held(lab)(line)

    assert lab.launch(lab.plan("run-1", room=1), place) == {"q-a": "release"}
    lab.now += timedelta(seconds=600)
    plan = lab.plan("run-2", room=1)
    assert plan.take == ("q-a", "q-c")
    assert lab.launch(plan, place) == {"q-a": "release", "q-c": "placed"}
    row = lab.queue.row("q-a") or {}
    assert (row["state"], row["attempts"], row["reason"]) == ("released", 0, held)


def test_a_freed_line_goes_first_and_the_line_behind_it_waits_uncounted() -> None:
    lab = _one_held_one_free()
    assert lab.launch(lab.plan("run-1", room=1), _q_a_is_held(lab)) == {
        "q-a": "release"
    }
    lab.now += timedelta(seconds=1)
    assert lab.launch(lab.plan("run-2", room=1)) == {
        "q-a": "placed",
        "q-c": "release",
    }
    assert lab.sent == ["q-a"]
    row = lab.queue.row("q-c") or {}
    assert (row["state"], row["attempts"]) == ("released", 0)


def test_a_held_line_adds_no_place_where_there_is_no_room() -> None:
    lab = _one_held_one_free()
    assert lab.launch(lab.plan("run-1", room=1), _q_a_is_held(lab)) == {
        "q-a": "release"
    }
    lab.now += timedelta(seconds=600)
    assert lab.plan("run-2", room=0).take == ()


def test_a_hold_named_after_a_long_run_of_other_refusals_uses_up_no_place() -> None:
    other = "REFUSED brief field is not readable on this host"
    output = "\n".join([other] * (REASON_CHARS // len(other) + 1) + [HELD_TICKET])
    assert output.index(HELD_TICKET) > REASON_CHARS
    lab = _one_held_one_free()

    def place(line: lane_queue.ModelLaneQueueLine) -> tuple[int, str]:
        return (3, output) if line.lane == "q-a" else _q_a_is_held(lab)(line)

    assert lab.launch(lab.plan("run-1", room=1), place) == {"q-a": "release"}
    lab.now += timedelta(seconds=600)
    plan = lab.plan("run-2", room=1)
    assert plan.take == ("q-a", "q-c")
    assert lab.launch(plan, place) == {"q-a": "release", "q-c": "placed"}
    row = lab.queue.row("q-a") or {}
    assert (row["state"], row["attempts"]) == ("released", 0)
    assert row["reason"].startswith(HELD_TICKET)


def test_a_held_line_is_sent_in_a_group_of_its_own() -> None:
    lanes = ("q-a", "q-held", "q-c", "q-d")
    order = HandlerQueuePlaces().handle(
        ModelQueuePlacesRequest(
            waiting=dict.fromkeys(lanes),
            hosts=dict.fromkeys(lanes, "lab"),
            pool_host="lab",
            places=0,
            extra=frozenset({"q-held"}),
        )
    )
    # The lines before and after it are not started beside it.
    assert order.groups == (("q-a",), ("q-held",), ("q-c", "q-d"))
