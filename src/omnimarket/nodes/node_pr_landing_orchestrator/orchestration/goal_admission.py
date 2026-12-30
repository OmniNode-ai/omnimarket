# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Whether the newest goal judgment lets one head be armed or enqueued (OMN-20866).

Pure: no clock and no read. No answer never means allowed, so an absent judgment,
one of another head and one older than its bound all refuse.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from omnimarket.enums.enum_pr_landing_goal_verdict import EnumPrLandingGoalVerdict
from omnimarket.enums.enum_pr_landing_refusal_detail import (
    EnumPrLandingRefusalDetail,
)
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
    repository: str,
    pr_number: int,
    now: datetime,
    max_age: timedelta,
) -> ModelPrLandingGateDecision:
    """The goal rule's answer for ``head_sha`` as of ``now``."""
    unknown = EnumPrLandingWithheldReason.GOAL_UNKNOWN
    detail = EnumPrLandingRefusalDetail
    if fact is None:
        return _refused(unknown, detail.JUDGMENT_MISSING.value)
    if fact.repository != repository or fact.pr_number != pr_number:
        return _refused(unknown, detail.OTHER_SUBJECT.value)
    if fact.head_sha != head_sha:
        return _refused(unknown, detail.OTHER_HEAD.value)
    if fact.observed_at > now:
        return _refused(unknown, detail.FROM_FUTURE.value)
    if now - fact.observed_at > max_age:
        return _refused(unknown, detail.TOO_OLD.value)
    if fact.verdict is not EnumPrLandingGoalVerdict.ADMITTED:
        return _refused(
            EnumPrLandingWithheldReason.GOAL_HELD,
            fact.reason or "the goal rule keeps it out",
        )
    return ModelPrLandingGateDecision()


__all__: list[str] = ["decide_goal"]
