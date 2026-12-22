# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The fix-push turn of a rerun and the cascade-rerun plan (act inventory rows rerun and cascade_rerun).

No decision-log row exists in ticks 16464 to 16763 for either kind, so each case is built from the landing controller script's
own branch: the rerun turn at shared-base handler.py:1607-1617 and cascade_reruns at landing_controller.py:4301.
"""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_pr_landing_cascade_rerun_plan_compute.handlers.handler_pr_landing_cascade_rerun_plan import (
    HandlerPrLandingCascadeRerunPlan,
)
from omnimarket.nodes.node_pr_landing_cascade_rerun_plan_compute.models.model_cascade_rerun_plan import (
    ModelCascadeRerunPlanRequest,
)
from omnimarket.nodes.node_pr_landing_rerun_request_compute.handlers.handler_pr_landing_rerun_turn import (
    HandlerPrLandingRerunTurn,
)
from omnimarket.nodes.node_pr_landing_rerun_request_compute.models.model_rerun_turn import (
    ModelRerunTurnRequest,
)

pytestmark = pytest.mark.unit

HEAD = "a" * 40
SUBJECT = "OmniNode-ai/omnimarket#1"


def _turn(**over: object) -> object:
    body: dict[str, object] = {
        "row_detail_chars": 200,
        "kind": "rerun",
        "subject": SUBJECT,
        "head_sha": HEAD,
        "fix_updates": {"omnimarket#1": {"head_sha": HEAD, "fix": "omnimarket#9"}},
    }
    body.update(over)
    return HandlerPrLandingRerunTurn().handle(
        ModelRerunTurnRequest.model_validate(body)
    )


def test_strict_rerun_becomes_an_update_branch_when_a_worker_pushed_the_cause_fix() -> (
    None
):
    answer = _turn()
    assert answer.next_action == "update_branch"  # type: ignore[attr-defined]
    assert answer.row is None  # type: ignore[attr-defined]


def test_strict_rerun_fix_push_updated_row_names_the_merged_fix() -> None:
    answer = _turn(update_result={"outcome": "updated", "detail": "a -> b"})
    row = answer.row  # type: ignore[attr-defined]
    assert (row.kind, row.outcome, row.detail) == (
        "update_branch",
        "updated",
        "cause fix omnimarket#9 merged: a -> b",
    )


def test_strict_rerun_fix_push_already_current_falls_back_to_the_rerun() -> None:
    answer = _turn(update_result={"outcome": "skipped", "detail": "current"})
    assert answer.next_action == "rerun"  # type: ignore[attr-defined]
    done = _turn(
        update_result={"outcome": "skipped", "detail": "current"},
        rerun_result={"outcome": "rerun", "detail": "queued"},
    )
    row = done.row  # type: ignore[attr-defined]
    assert (row.kind, row.outcome) == ("rerun", "rerun")
    assert (
        row.detail
        == "cause fix omnimarket#9 merged: update-branch skipped: current; queued"
    )


def test_strict_rerun_without_a_fix_push_is_a_plain_rerun_of_the_head() -> None:
    for kind in ("rerun", "eligibility_rerun"):
        answer = _turn(kind=kind, fix_updates={})
        assert answer.next_action == "rerun"  # type: ignore[attr-defined]
        assert answer.head_sha == HEAD  # type: ignore[attr-defined]
    moved = _turn(
        fix_updates={"omnimarket#1": {"head_sha": "c" * 40, "fix": "omnimarket#9"}}
    )
    assert moved.next_action == "rerun"  # type: ignore[attr-defined]


def _cascade(**over: object) -> object:
    body: dict[str, object] = {
        "actions": [{"subject": "OmniNode-ai/omnimarket#5"}],
        "rerun_now": {"omnimarket#1": HEAD, "omnimarket#5": "d" * 40},
        "shared_base_wait": ["omnimarket#3"],
    }
    body.update(over)
    return HandlerPrLandingCascadeRerunPlan().handle(
        ModelCascadeRerunPlanRequest.model_validate(body)
    )


def test_strict_cascade_rerun_plans_each_dependent_the_tick_does_not_act_on() -> None:
    plan = _cascade(rerun_now={"omnimarket#3": "e" * 40, "omnimarket#1": HEAD})
    assert [(r.subject, r.head_sha) for r in plan.reruns] == [("omnimarket#1", HEAD)]  # type: ignore[attr-defined]
    assert plan.skipped == {"omnimarket#3": "shared_base_wait"}  # type: ignore[attr-defined]


def test_strict_cascade_rerun_leaves_a_pr_the_decision_acts_on_to_that_action() -> None:
    plan = _cascade()
    assert [r.subject for r in plan.reruns] == ["omnimarket#1"]  # type: ignore[attr-defined]
    assert plan.skipped == {"omnimarket#5": "acted"}  # type: ignore[attr-defined]


def test_strict_cascade_rerun_rows_carry_the_effects_outcome() -> None:
    plan = _cascade(
        results={
            "omnimarket#1": {"outcome": "rerun", "detail": "queued"},
        }
    )
    assert [(r.kind, r.subject, r.outcome, r.detail) for r in plan.rows] == [  # type: ignore[attr-defined]
        ("cascade_rerun", "omnimarket#1", "rerun", "queued")
    ]
    assert plan.rows[0].lease_id is None  # type: ignore[attr-defined]
