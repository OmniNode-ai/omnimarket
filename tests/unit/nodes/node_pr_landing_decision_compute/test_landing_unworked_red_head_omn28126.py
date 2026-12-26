# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A red head past the unworked bound gets a worker, not the same deferred update (OMN-28126).

The recorded case is pull request 2806 of the plugin repository, 2026-12-25: 35 of its 71
recorded no-worker reasons were ``controller_action update_branch`` on a red
head, and it had no fix worker for 175 minutes. The controller releases a
deferred update's head from the record's ``update_heads``, so the next tick
chose the same update again and returned before the worker path. The head and
red checks below are the PR watcher's read of the pull request; the replayed
merge state is ``behind``, the strict base whose update is deferred.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from omnimarket.nodes.node_pr_landing_decision_compute.handlers.handler_pr_landing_decision import (
    decide_landing,
)
from omnimarket.nodes.node_pr_landing_decision_compute.models.model_landing_decision import (
    ModelLandingDecision,
)
from omnimarket.nodes.node_pr_landing_decision_compute.models.model_landing_facts import (
    ModelLandingFacts,
    ModelLandingPolicy,
)

KEY = "OmniNode-ai/omnimarket#2806"  # recorded number; the repository is a stand-in
HEAD = "b29e034aa9964d93038556618a91a019ea127d8a"
NEW_HEAD = "9e2a5a39f1c96212edbaee6e839b9ae85d31937a"
START = datetime(2026, 12, 25, 0, 23, tzinfo=UTC)
BOUND = 3600
UPDATE = [("update_branch", KEY)]
WORKER = [("dispatch_worker", KEY)]


def _tick(
    minutes: int,
    state: dict[str, Any] | None,
    *,
    load1: float = 0.0,
    **fields: Any,
) -> ModelLandingDecision:
    pr = {
        "pr": KEY,
        "head_sha": HEAD,
        "state": "open",
        "ci": "red",
        "red_class": "product",
        "red_checks": ["validate-plugin", "validator-tests (5/10)"],
        "merge_state": "behind",
        "suspensions": [],
        "collaborator": False,
        "created_at": "2026-12-24T20:00:00Z",
        **fields,
    }
    return decide_landing(
        ModelLandingFacts.model_validate(
            {
                "tick": 100 + minutes,
                "observed_at": (START + timedelta(minutes=minutes)).isoformat(),
                "prs": [pr],
                "state": state or {"last_tick": 99 + minutes},
                "load1": load1,
                "available_engines": ["claude_sonnet", "claude_opus"],
            }
        )
    )


def _deferred(decision: ModelLandingDecision) -> dict[str, Any]:
    """The next state as the controller writes it after deferring the update."""
    state = decision.next_state.model_dump(mode="json")
    for record in state["records"]:
        record["update_heads"] = []
    return state


def _actions(decision: ModelLandingDecision) -> list[tuple[str, str]]:
    return [(a.kind.value, a.subject) for a in decision.actions]


def test_the_bound_is_the_contract_default() -> None:
    assert ModelLandingPolicy().unworked_red_seconds == BOUND


def test_a_deferred_update_gives_way_to_a_worker_past_the_bound() -> None:
    first = _tick(0, None)
    assert _actions(first) == UPDATE
    inside = _tick(60, _deferred(first))
    assert _actions(inside) == UPDATE
    past = _tick(65, _deferred(inside))
    assert _actions(past) == WORKER
    assert past.actions[0].head_sha == HEAD


def test_the_clock_runs_across_a_new_red_or_pending_head() -> None:
    first = _tick(0, None)
    pending = _tick(
        30,
        _deferred(first),
        head_sha=NEW_HEAD,
        ci="pending",
        red_class=None,
        red_checks=[],
        merge_state="blocked",
    )
    past = _tick(65, _deferred(pending), head_sha=NEW_HEAD)
    assert _actions(past) == WORKER


def test_a_green_head_restarts_the_clock() -> None:
    first = _tick(0, None)
    green = _tick(
        30,
        _deferred(first),
        ci="green",
        red_class=None,
        red_checks=[],
        merge_state="behind",
    )
    again = _tick(65, _deferred(green))
    assert _actions(again) == UPDATE


@pytest.mark.parametrize("suspension", ["hold", "do_not_land", "draft", "owned"])
def test_a_hold_draft_or_live_lane_sends_no_worker_and_restarts_the_clock(
    suspension: str,
) -> None:
    first = _tick(0, None)
    held = _tick(65, _deferred(first), suspensions=[suspension])
    assert _actions(held) == []
    released = _tick(70, _deferred(held))
    assert _actions(released) == UPDATE


def test_a_leased_head_is_not_given_a_second_worker() -> None:
    first = _tick(0, None)
    past = _tick(65, _deferred(first))
    assert _actions(past) == WORKER
    after = _tick(70, past.next_state.model_dump(mode="json"))
    assert _actions(after) == []


def test_the_update_still_goes_when_no_worker_can_start() -> None:
    first = _tick(0, None)
    loaded = _tick(65, _deferred(first), load1=1000.0)
    assert _actions(loaded) == UPDATE
