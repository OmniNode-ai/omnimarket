# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The goal check steers by the customer-path step score per environment, not the merge count (OMN-26999).

RULING 2026-12-11T15:50:46Z replaced the merges-per-hour goal with the steps of the customer path passing on
each environment, beta blockers first. Without ``path_steps`` the legacy line is unchanged (parity tests).
"""

from __future__ import annotations

from typing import Any

import pytest

from omnimarket.nodes.node_throughput_goal_check_compute.handlers.handler_throughput_goal_check import (
    HandlerThroughputGoalCheck,
)
from omnimarket.nodes.node_throughput_goal_check_compute.models.model_throughput_goal_check import (
    ModelGoalScope,
    ModelThroughputGoalCheckRequest,
)

pytestmark = pytest.mark.unit

NOW = "2026-12-13T04:00:00Z"


def _request(
    path_steps: list[dict[str, str]] | None,
) -> ModelThroughputGoalCheckRequest:
    scope = ModelGoalScope(ruling="r")
    body: dict[str, Any] = {"now": NOW, "scope": scope, "watcher_state": {"prs": {}}}
    if path_steps is not None:
        body["path_steps"] = path_steps
    return ModelThroughputGoalCheckRequest(**body)


STEPS = [
    {"environment": "dev", "step": "install", "state": "pass"},
    {"environment": "dev", "step": "sign_in", "state": "fail"},
    {"environment": "dev", "step": "send_work", "state": "unread"},
    {"environment": "staging", "step": "install", "state": "fail"},
]


def test_goal_line_leads_with_the_path_score_per_environment() -> None:
    result = HandlerThroughputGoalCheck().handle(_request(STEPS))
    assert result.goal_line.startswith("GOAL path dev=1/3 staging=0/1 |")
    assert result.cells["path_score"] == {
        "dev": {"pass": 1, "total": 3, "red": ["sign_in"], "unread": ["send_work"]},
        "staging": {"pass": 0, "total": 1, "red": ["install"], "unread": []},
    }


def test_the_merge_count_is_velocity_detail_not_the_goal() -> None:
    result = HandlerThroughputGoalCheck().handle(_request(STEPS))
    head = result.goal_line.split(" | ")[0]
    assert "merges" not in head
    assert "rate_ok" not in head


def test_a_red_step_is_a_finding_that_blocks_the_beta_first() -> None:
    result = HandlerThroughputGoalCheck().handle(_request(STEPS))
    loops = {f.loop for f in result.findings}
    assert "goal-path:dev:sign_in" in loops
    assert "goal-path:staging:install" in loops
    assert "goal-path:dev:install" not in loops


def test_an_empty_path_is_said_loudly_not_scored_as_met() -> None:
    result = HandlerThroughputGoalCheck().handle(_request([]))
    assert result.goal_line.startswith("GOAL path unread |")
    assert any(f.loop == "goal-path" and f.level == "unknown" for f in result.findings)


def test_no_path_steps_keeps_the_legacy_line() -> None:
    result = HandlerThroughputGoalCheck().handle(_request(None))
    assert result.goal_line.startswith("GOAL changed=")


def test_an_unread_path_is_said_with_its_reason_not_the_legacy_merge_line() -> None:
    scope = ModelGoalScope(ruling="r")
    request = ModelThroughputGoalCheckRequest(
        now=NOW,
        scope=scope,
        watcher_state={"prs": {}},
        path_steps_unread="/s/path-steps.json: No such file or directory",
    )
    result = HandlerThroughputGoalCheck().handle(request)
    assert result.goal_line.startswith(
        "GOAL path unread | /s/path-steps.json: No such file or directory |"
    )
    assert any(f.loop == "goal-path" and f.level == "unknown" for f in result.findings)
