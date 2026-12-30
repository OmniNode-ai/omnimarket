# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Whether the newest goal judgment lets one head be armed or enqueued (OMN-20866).

Pure: no clock and no read. No answer never means allowed, so an absent judgment,
one of another head and one older than its bound all refuse.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from omnimarket.enums.enum_pr_landing_goal_verdict import EnumPrLandingGoalVerdict
from omnimarket.models.pr_landing_goal import ModelPrLandingGoalJudged
from omnimarket.nodes.node_pr_landing_orchestrator.models.model_pr_landing_gate_facts import (
    EnumPrLandingWithheldReason,
    ModelPrLandingGateDecision,
)


def _refused(
    reason: EnumPrLandingWithheldReason, detail: str
) -> ModelPrLandingGateDecision:
    return ModelPrLandingGateDecision(withheld=reason, detail=detail)


def decide_goal(
    fact: ModelPrLandingGoalJudged | None,
    head_sha: str,
    *,
    now: datetime,
    max_age: timedelta,
) -> ModelPrLandingGateDecision:
    """The goal rule's answer for ``head_sha`` as of ``now``."""
    unknown = EnumPrLandingWithheldReason.GOAL_UNKNOWN
    if fact is None:
        return _refused(unknown, "no goal judgment of this pull request")
    if fact.head_sha != head_sha:
        return _refused(
            unknown, f"the goal judgment is of another head {fact.head_sha}"
        )
    if now - fact.observed_at > max_age:
        return _refused(
            unknown,
            f"the goal judgment of {fact.observed_at.isoformat()} is older than "
            f"{int(max_age.total_seconds())}s",
        )
    if fact.verdict is not EnumPrLandingGoalVerdict.ADMITTED:
        return _refused(
            EnumPrLandingWithheldReason.GOAL_HELD,
            fact.reason or "the goal rule keeps it out",
        )
    return ModelPrLandingGateDecision()


__all__: list[str] = ["decide_goal"]
