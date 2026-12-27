# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""No worker instruction merges the base into a head with no conflict and no base repair (OMN-27903 AC5).

A merge of the base makes a new head, which voids the head's Lab proof: the merge gate accepts only a Lab line naming the
exact head. So the base is merged only for a real conflict, or for a red the base has repaired (a failed check of the
head reads success at the base tip, completed after the head's failure). This judges the texts OmniMarket hands a
worker: the escalation briefs, the conflict briefs, the lane work loop's base-inherited action and the CI verdict's
stuck-check-suite line. The bounded paragraphs are read from the node that emits them.
"""

from __future__ import annotations

import re
from typing import Any

import pytest

from omnimarket.nodes.node_ci_state_verdict_compute.handlers.handler_ci_state_verdict import (
    HandlerCiStateVerdict,
)
from omnimarket.nodes.node_ci_state_verdict_compute.models.model_ci_state_verdict import (
    ModelCiStateVerdictRequest,
)
from omnimarket.nodes.node_lane_work_reducer.handlers.handler_lane_work_reducer import (
    HandlerLaneWorkReducer,
)
from omnimarket.nodes.node_lane_work_reducer.models.model_lane_work_fold_input import (
    ModelLaneWorkFoldInput,
)
from omnimarket.nodes.node_lane_work_reducer.models.model_lane_work_reducer_config import (
    ModelLaneWorkReducerConfig,
)
from omnimarket.nodes.node_pr_landing_decision_compute.models.enum_landing import (
    EnumLandingBriefClass,
)
from omnimarket.nodes.node_pr_landing_decision_compute.models.model_landing_decision import (
    BRIEF_INSTRUCTIONS,
)
from omnimarket.nodes.node_pr_landing_escalation_plan_compute.handlers.handler_landing_blocked_head import (
    ESCALATION_CONFLICT,
    ESCALATION_DECIDE,
    ESCALATION_TRIAGE,
)

pytestmark = pytest.mark.unit

# A clause that tells a worker to take the base into the head.
_MERGES_BASE = re.compile(
    r"\bmerg(?:e|ing) (?:origin/\S+|the (?:base|landing)\b)|\bupdate-branch\b",
    re.IGNORECASE,
)
# What allows it: a conflict, or a success at the base tip that came after the head's failure.
_CONFLICT = re.compile(r"\bconflict", re.IGNORECASE)
_BASE_REPAIR = re.compile(
    r"success at the base tip\b.*\bafter this head's (?:run of it )?fail",
    re.IGNORECASE | re.DOTALL,
)
# A clause that forbids the merge is not an instruction to merge.
_FORBIDS = re.compile(r"\b(?:never|not)\b[^.;]*\bmerg", re.IGNORECASE)

OLD_INSTRUCTION = (
    "When the same check name reads success at the base tip and this head's run of it is older than that tip, merge "
    "origin/{base} into the branch and push (fix_submitted)."
)
OLD_DECIDE_CLAUSE = "merge origin/{base} into the branch and resolve it (fix_submitted)"


def unconditional_base_merges(text: str) -> list[str]:
    """Each clause of ``text`` that orders a base merge and names neither a conflict nor a later base repair."""
    clauses = [c.strip() for c in re.split(r"(?<=[.;])\s+|\n", text) if c.strip()]
    return [
        clause
        for clause in clauses
        if _MERGES_BASE.search(clause)
        and not _FORBIDS.search(clause)
        and not _CONFLICT.search(clause)
        and not _BASE_REPAIR.search(clause)
    ]


@pytest.mark.parametrize("planted", [OLD_INSTRUCTION, OLD_DECIDE_CLAUSE])
def test_the_old_instruction_is_refused(planted: str) -> None:
    """The control: the text a head with no conflict and no base repair was given is caught."""
    assert unconditional_base_merges(planted) == [planted]


@pytest.mark.parametrize(
    "text",
    [
        ESCALATION_TRIAGE,
        ESCALATION_DECIDE,
        ESCALATION_CONFLICT,
        BRIEF_INSTRUCTIONS[EnumLandingBriefClass.CONFLICT_MECHANICAL],
        BRIEF_INSTRUCTIONS[EnumLandingBriefClass.CONFLICT_SUBSTANTIVE],
        BRIEF_INSTRUCTIONS[EnumLandingBriefClass.REAL_RED],
        BRIEF_INSTRUCTIONS[EnumLandingBriefClass.CASCADE_RED],
    ],
    ids=[
        "triage",
        "decide",
        "conflict",
        "conflict-mechanical",
        "conflict-substantive",
        "real-red",
        "cascade-red",
    ],
)
def test_a_worker_brief_merges_the_base_only_for_a_conflict_or_a_repair(
    text: str,
) -> None:
    assert unconditional_base_merges(text) == []


@pytest.mark.parametrize(
    "text", [ESCALATION_TRIAGE, ESCALATION_DECIDE], ids=["triage", "decide"]
)
def test_an_escalation_brief_keeps_the_head_otherwise(text: str) -> None:
    assert "Otherwise never merge the base" in text
    assert "voids the head's Lab line" in text


def test_the_base_inherited_action_waits_for_the_base_repair() -> None:
    handler = HandlerLaneWorkReducer()
    config = ModelLaneWorkReducerConfig(help_tiers=())
    state = handler.initial_state("red", config=config)
    result = handler.reduce(
        state,
        ModelLaneWorkFoldInput(kind="log_read", red_kind="base_inherited"),
        "2026-12-27T00:00:00Z",
        config,
    )
    (intent,) = result.intents
    assert intent.name == "merge_base_and_commit"
    instruction = str(intent.inputs["do"])
    assert _MERGES_BASE.search(instruction), instruction
    assert unconditional_base_merges(instruction) == []


def test_a_stuck_check_suite_does_not_order_a_base_update() -> None:
    sha = "a" * 40
    payload: dict[str, Any] = {
        "operation": "live",
        "full": "OmniNode-ai/omnimarket",
        "number": "42",
        "now": "2026-10-09T12:00:00Z",
        "live_flag": True,
        "pr": {
            "headRefOid": sha,
            "isDraft": False,
            "baseRefName": "dev",
            "mergeable": "MERGEABLE",
            "mergeStateStatus": "BLOCKED",
            "autoMergeRequest": None,
            "updatedAt": "2026-10-09T11:00:00Z",
            "state": "OPEN",
            "labels": [],
        },
        "required": {"CI Summary": "ruleset"},
        "check_runs": [
            {
                "id": 1,
                "name": "CI Summary",
                "status": "completed",
                "conclusion": "success",
                "started_at": "2026-10-09T11:00:00Z",
                "completed_at": "2026-10-09T11:05:00Z",
                "details_url": "https://github.com/o/r/actions/runs/9/job/8",
                "suite": 5,
            }
        ],
        "check_runs_total": 1,
        "check_suites": [
            {
                "id": 77,
                "app": "codecov",
                "status": "queued",
                "conclusion": None,
                "created_at": "2026-10-09T09:00:00Z",
                "updated_at": "2026-10-09T09:00:00Z",
            }
        ],
        "check_suites_read": True,
    }
    result = HandlerCiStateVerdict().handle(ModelCiStateVerdictRequest(**payload))
    (line,) = [x for x in result.stdout_lines if "STUCK-CHECK-SUITE" in x]
    assert unconditional_base_merges(line) == [], line
