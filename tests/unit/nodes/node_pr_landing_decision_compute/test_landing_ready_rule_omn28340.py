# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The landing worker's brief keeps a change that merges, closes, verifies or signs in as a draft.

Each worker prompt carries the brief's ``push_rule``, so the rule is read there, on
the briefs the decision itself dispatches and on every brief class.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from omnimarket.nodes.node_pr_landing_decision_compute.models.enum_landing import (
    EnumLandingEngine,
)
from omnimarket.nodes.node_pr_landing_decision_compute.models.model_landing_decision import (
    BRIEF_INSTRUCTIONS,
    CAUSE_BRIEF_CLASSES,
    ModelLandingCauseBrief,
    ModelLandingWorkerBrief,
)
from tests.unit.nodes.node_pr_landing_decision_compute.test_landing_decision_causes import (
    CHECK,
    OTHER,
    CauseWorld,
    Pr,
    three,
)

pytestmark = pytest.mark.unit

RULE = (
    "A landing worker NEVER makes ready a change that merges, closes, verifies "
    "tickets or handles a login: leave that pull request a draft."
)


def _dispatched_briefs() -> tuple[ModelLandingWorkerBrief, ModelLandingCauseBrief]:
    """One tick with a shared cause and one lone red PR: one brief of each kind."""
    lone = Pr(1, repo=OTHER, annotations={CHECK: "unrelated"})
    actions = CauseWorld([*three(), lone]).step().actions
    (per_pr,) = [a.brief for a in actions if a.brief is not None]
    (cause,) = [a.cause_brief for a in actions if a.cause_brief is not None]
    return per_pr, cause


def test_landing_ready_rule_is_in_the_dispatched_per_pr_brief() -> None:
    per_pr, _ = _dispatched_briefs()
    assert RULE in per_pr.push_rule


def test_landing_ready_rule_is_in_the_dispatched_cause_brief() -> None:
    _, cause = _dispatched_briefs()
    assert RULE in cause.push_rule


def test_landing_ready_rule_is_in_every_brief_class() -> None:
    lease = {
        "lease_id": 1,
        "engine": EnumLandingEngine.CLAUDE_SONNET,
        "deadline_at": datetime(2026, 9, 28, tzinfo=UTC),
    }
    for brief_class, text in BRIEF_INSTRUCTIONS.items():
        worker = ModelLandingWorkerBrief(
            brief_class=brief_class,
            instructions=text,
            pr="acme/app#1",
            head_sha="a" * 40,
            **lease,
        )
        assert RULE in worker.push_rule, brief_class
    _, dispatched = _dispatched_briefs()
    for brief_class in CAUSE_BRIEF_CLASSES:
        cause = ModelLandingCauseBrief(
            brief_class=brief_class,
            instructions=BRIEF_INSTRUCTIONS[brief_class],
            cause=dispatched.cause,
            repo=dispatched.repo,
            members=dispatched.members,
            attempt=1,
            **lease,
        )
        assert RULE in cause.push_rule, brief_class


@pytest.mark.parametrize("kind", ["per_pr", "cause"])
def test_landing_ready_rule_cannot_be_dropped_from_a_brief(kind: str) -> None:
    per_pr, cause = _dispatched_briefs()
    brief = per_pr if kind == "per_pr" else cause
    data = brief.model_dump()
    data["push_rule"] = brief.push_rule.replace(RULE, "").strip()
    with pytest.raises(ValueError, match="fixed"):
        type(brief).model_validate(data)
