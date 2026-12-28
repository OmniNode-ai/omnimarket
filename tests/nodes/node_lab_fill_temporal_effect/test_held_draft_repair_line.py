# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A repair line of a change that is now a draft is not leased, and every code brief says how to end on a draft (OMN-27100).

Recorded case: q-pr-omnimarket-9014-398730f6 was queued from facts read at 20:06Z on 2026-12-25, its change was set back
to draft at 22:44Z, and the line was placed at 01:22Z. The lane could neither mark it ready nor hand it off.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from omnimarket.nodes.node_floor_fill_orchestrator.handlers.handler_floor_fill_work_queue import (
    HandlerFloorFillWorkQueue,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.store import (
    InMemoryFloorStateStore,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers import gone_pr, lane_queue
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.handler_queue_places import (
    HandlerQueuePlaces,
)
from tests.nodes.node_lab_fill_temporal_effect.complete_reading import plan_tick

pytestmark = pytest.mark.unit

T0 = datetime(2026, 12, 26, 1, 22, tzinfo=UTC)
REPAIR = "q-pr-omnimarket-9014-398730f6"
STORED = "q-budgetstep8515-1850"
BOUNDS = lane_queue.ModelLaneQueueBounds(
    shortfall_percent=25,
    max_parallel=2,
    max_attempts=4,
    max_stop_answers_in_a_row=3,
    pool_host="lab",
    settle_seconds=900,
    claim_grace_seconds=900,
    claim_lookback_seconds=10800,
    max_restarts=1,
)


def _line(lane: str, ticket: str, pr: str, brief: str) -> str:
    return "\t".join((lane, ticket, "omnimarket", "lab", pr, brief, "sonnet"))


def _queue() -> HandlerFloorFillWorkQueue:
    queue = HandlerFloorFillWorkQueue(
        store=InMemoryFloorStateStore(), now=lambda: T0, lease_ttl_seconds=600
    )
    lines = [
        _line(lane, ticket, pr, f"continues-pr={pr} repair it.\\nkind: analysis")
        for lane, ticket, pr in (
            (REPAIR, "OMN-28310", "omnimarket#9014"),
            (STORED, "OMN-21365", "omnimarket#8515"),
        )
    ]
    queue.enqueue_documents(lane_queue.read_lines("\n".join(lines) + "\n"))
    return queue


def _state(path: Path, draft: bool) -> Path:
    facts = {"state": "OPEN", "draft": draft}
    prs = {name: {"facts": facts} for name in ("omnimarket#9014", "omnimarket#8515")}
    path.write_text(json.dumps({"prs": prs}), encoding="utf-8")
    return path


def _plan(
    queue: HandlerFloorFillWorkQueue, state: Path, run: str = "run-1"
) -> set[str]:
    plan = plan_tick(
        queue,
        placer=run,
        room=5,
        claimed=(),
        now=T0,
        bounds=BOUNDS,
        draft_pr=gone_pr.watcher_drafts(state),
        places=HandlerQueuePlaces(),
    )
    return set(plan.take)


def test_a_repair_line_of_a_draft_waits_and_is_taken_once_ready(tmp_path: Path) -> None:
    queue = _queue()
    state = _state(tmp_path / "state.json", draft=True)

    assert _plan(queue, state) == {STORED}
    assert REPAIR in queue.pending()

    assert REPAIR in _plan(queue, _state(state, draft=False), "run-2")


def test_an_unread_watcher_state_holds_nothing(tmp_path: Path) -> None:
    assert _plan(_queue(), tmp_path / "absent.json") == {REPAIR, STORED}


def test_only_a_code_brief_says_how_to_end_on_a_draft() -> None:
    code = lane_queue.ModelLaneQueueLine(
        lane=STORED,
        ticket="OMN-21365",
        repo="omnimarket",
        host="lab",
        pr="omnimarket#8515",
        brief="repair it.",
        model="sonnet",
    )
    reading = code.model_copy(update={"brief": "kind: analysis\\nread it"})

    assert lane_queue.DRAFT_HELD_LINE in lane_queue.task_text(code)
    assert lane_queue.DRAFT_HELD_LINE not in lane_queue.task_text(reading)
