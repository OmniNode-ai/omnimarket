# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A second lane for one pull request is leased by that pull request, not by its ticket (OMN-24049).

A second lane accepts a change another lane wrote. While it waited for the ticket's one lease, it started late. A line
declares itself with ``second-lane-pr=<repo>#<n>`` on a line of its own; every other line keeps one lane per ticket.
"""

from __future__ import annotations

from collections.abc import Collection
from datetime import UTC, datetime

import pytest

from omnimarket.nodes.node_floor_fill_orchestrator.handlers.handler_floor_fill_work_queue import (
    HandlerFloorFillWorkQueue,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.store import (
    InMemoryFloorStateStore,
)
from omnimarket.nodes.node_lab_fill_temporal_effect import runtime_lane_queue_fill
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers import (
    lane_queue,
    queue_intake,
)

pytestmark = pytest.mark.unit

T0 = datetime(2026, 12, 14, 20, 0, tzinfo=UTC)
_BRIEF = "fix {n}\\nticket-criteria: OMN-1\\n> AC1: c -- falsifier: f\\nproves: AC1"
_SECOND = _BRIEF + "\\nsecond-lane-pr={pr}"


def _line(lane: str, brief: str, pr: str = "-") -> str:
    return f"{lane}\tOMN-1\tomnimarket\tlab\t{pr}\t{brief}\tsonnet\n"


def _second(lane: str, pr: str) -> str:
    return _line(lane, _SECOND.format(n=lane, pr=pr), pr)


def _plan(
    *lines: str,
    busy_tickets: Collection[str] = (),
    busy_prs: Collection[str] = (),
) -> tuple[str, ...]:
    queue = HandlerFloorFillWorkQueue(
        store=InMemoryFloorStateStore(), now=lambda: T0, lease_ttl_seconds=600
    )
    queue.enqueue_documents(lane_queue.read_lines("".join(lines)))
    kwargs = {"busy_prs": busy_prs} if busy_prs else {}
    return lane_queue.plan_tick(
        queue,
        placer="run-1",
        room=6,
        claimed=set(),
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
        **kwargs,
    ).take


def test_a_second_lane_is_leased_while_another_lane_holds_its_ticket() -> None:
    assert _plan(_second("q-2", "omnimarket#7"), busy_tickets={"OMN-1"}) == ("q-2",)


def test_a_second_lane_is_held_while_a_live_lane_claims_its_pull_request() -> None:
    assert (
        _plan(
            _second("q-2", "omnimarket#7"),
            busy_tickets={"OMN-1"},
            busy_prs={"omnimarket#7"},
        )
        == ()
    )


def test_a_live_claim_of_another_pull_request_does_not_hold_it() -> None:
    assert _plan(
        _second("q-2", "omnimarket#7"),
        busy_tickets={"OMN-1"},
        busy_prs={"omnimarket#8"},
    ) == ("q-2",)


def test_two_second_lanes_of_one_pull_request_are_never_both_taken() -> None:
    assert _plan(_second("q-a", "omnimarket#7"), _second("q-b", "omnimarket#7")) == (
        "q-a",
    )


def test_a_line_continuing_the_pull_request_holds_its_second_lane() -> None:
    author = _line(
        "q-author",
        _BRIEF.format(n="a") + "\\ncontinues-pr=omnimarket#7",
        "omnimarket#7",
    )
    assert _plan(author, _second("q-2", "omnimarket#7")) == ("q-author",)


def test_every_other_line_keeps_one_lane_per_ticket() -> None:
    ordinary = _line("q-o", _BRIEF.format(n="o"))
    assert _plan(ordinary, busy_tickets={"OMN-1"}) == ()
    assert _plan(_second("q-2", "omnimarket#7"), ordinary) == ("q-2",)


def test_a_cell_quoted_inside_a_sentence_declares_no_second_lane() -> None:
    quoted = _line(
        "q-o", _BRIEF.format(n="o") + "\\nthe cell second-lane-pr=omnimarket#7 is new"
    )
    assert _plan(quoted, busy_tickets={"OMN-1"}) == ()


def test_the_declared_pull_request_must_be_the_pr_cell() -> None:
    brief = "do it\nsecond-lane-pr=omnimarket#7"
    refused = queue_intake.intake_problems("OMN-1", "-", brief)
    assert any("second-lane-pr=omnimarket#7" in each for each in refused)
    kept = queue_intake.intake_problems("OMN-1", "omnimarket#7", brief)
    assert not any("second-lane-pr" in each for each in kept)


def test_a_running_lane_claim_carries_its_pull_request() -> None:
    rows = [
        {
            "row_type": "CLAIM",
            "row_lane": "q-author",
            "raw_row": "2026-12-14T19:00:00Z | CLAIM | lane=q-author | ticket=OMN-1 | host=h1 | run=r1 "
            "| pr=OmniNode-ai/omnimarket#7,omnimarket#9 | host=h1",
        }
    ]
    place = runtime_lane_queue_fill._digest(rows, "host=")["claims"][0][3]
    claim = runtime_lane_queue_fill.ModelOpenClaim(
        lane="q-author",
        at=T0,
        host=place[0],
        run=place[1],
        ticket=place[2],
        pr=place[3],
    )
    lanes = runtime_lane_queue_fill.ModelLaneRows(
        claimed=frozenset({"q-author"}),
        running=frozenset({"q-author"}),
        open_claims=(claim,),
    )
    assert runtime_lane_queue_fill.running_prs(lanes) == {
        "omnimarket#7",
        "omnimarket#9",
    }
