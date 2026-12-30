# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Once a newer attempt of a run has taken a queue line over, the older attempt changes nothing on it."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from omnimarket.nodes.node_floor_fill_orchestrator.handlers.handler_floor_fill_work_queue import (
    INDEX_KEY,
    LEASE_PREFIX,
    STATE_LEASED,
    HandlerFloorFillWorkQueue,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.store import (
    InMemoryFloorStateStore,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers import (
    handler_queue_step_admission as admission,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.handler_queue_step_admission import (
    HandlerQueueStepAdmission,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_queue_step_admission import (
    ModelQueueStepAdmissionRequest,
)

pytestmark = pytest.mark.unit

T0 = datetime(2026, 12, 30, 1, 0, tzinfo=UTC)
RUN = "lane-queue-fill-run"
# A job read that answers "no such job": exit 0 and no output.
NO_CLUSTER_JOB = {
    "second_filler": {"job": "fill-tick", "read_argv": ["true"]},
    "lane_rows": {"timeout_seconds": 30},
}


def _queue(
    store: InMemoryFloorStateStore, verb: str = "", attempt: int = 0
) -> HandlerFloorFillWorkQueue:
    """The queue of one step attempt, as the step's admission gives it; with no verb, a caller that names no attempt."""
    env = {"ONEX_RUN_STEP_KEY": f"{RUN}/step", "PATH": "/usr/bin:/bin"}
    if attempt:
        env["ONEX_RUN_STEP_ATTEMPT"] = str(attempt)
    admitted = HandlerQueueStepAdmission().handle(
        ModelQueueStepAdmissionRequest(
            verb=verb, env=env, config=NO_CLUSTER_JOB, store=store
        )
    )
    assert admitted.refused == ""
    return HandlerFloorFillWorkQueue(
        store=admitted.store, now=lambda: T0, lease_ttl_seconds=600
    )


def _calls() -> dict[str, Callable[[HandlerFloorFillWorkQueue], bool]]:
    return {
        "release": lambda q: q.release("a", RUN, "why"),
        "refuse": lambda q: q.refuse("a", RUN, "why"),
        "complete": lambda q: q.complete("a", RUN),
        "renew": lambda q: q.renew("a", RUN),
        "mark_started": lambda q: q.mark_started("a", RUN),
        "clear_started": lambda q: q.clear_started("a", RUN),
        "lease": lambda q: q.lease("a", RUN),
    }


@pytest.mark.parametrize("call", list(_calls()))
def test_older_attempt_changes_nothing(call: str) -> None:
    store = InMemoryFloorStateStore()
    older = _queue(store, verb="queue-plan", attempt=1)
    older.enqueue(["a"])
    assert older.lease("a", RUN)
    newer = _queue(store, verb="queue-plan", attempt=2)
    assert newer.held_by(RUN) == ("a",)
    before = store.load(LEASE_PREFIX + "a")

    assert _calls()[call](older) is False
    assert store.load(LEASE_PREFIX + "a") == before


def test_older_attempt_changes_nothing_after_the_newer_released() -> None:
    store = InMemoryFloorStateStore()
    older = _queue(store, verb="queue-plan", attempt=1)
    older.enqueue(["a"])
    assert older.lease("a", RUN)
    newer = _queue(store, verb="queue-plan", attempt=2)
    assert newer.release("a", RUN, "back")
    before = store.load(LEASE_PREFIX + "a")

    assert older.lease("a", RUN) is False
    assert store.load(LEASE_PREFIX + "a") == before


def test_older_attempt_changes_nothing_and_a_launch_attempt_outranks_the_plan() -> None:
    store = InMemoryFloorStateStore()
    plan = _queue(store, verb="queue-plan", attempt=3)
    plan.enqueue(["a"])
    assert plan.lease("a", RUN)
    place = _queue(store, verb="queue-place", attempt=1)
    assert place.mark_started("a", RUN)

    assert plan.complete("a", RUN) is False
    assert place.complete("a", RUN)


def test_older_attempt_changes_nothing_but_an_earlier_row_stays_readable() -> None:
    store = InMemoryFloorStateStore()
    row = {"holder": RUN, "state": "leased", "expires_at": "2026-12-30T01:05:00+00:00"}
    assert store.compare_and_set(LEASE_PREFIX + "a", 0, 1, json.dumps(row))
    newer = _queue(store, verb="queue-plan", attempt=1)
    newer.enqueue(["a"])

    assert newer.row("a") == row
    assert newer.complete("a", RUN)


def test_older_attempt_changes_nothing_by_the_keys_the_queue_writes() -> None:
    assert (admission.INDEX_KEY, admission.LEASE_PREFIX, admission.STATE_LEASED) == (
        INDEX_KEY,
        LEASE_PREFIX,
        STATE_LEASED,
    )
