# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The one rule of a goal judgment names its subject and why it is unknown (OMN-20866)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest

from omnimarket.models.pr_landing_goal import ModelPrLandingGoalJudged
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.goal_admission import (
    decide_goal,
)

pytestmark = pytest.mark.unit

_NOW = datetime(2026, 9, 27, 8, 0, 0, tzinfo=UTC)
_MAX = timedelta(seconds=900)
_REPO = "example-org/example-repo"
_HEAD = "1" * 40


def _fact(**change: Any) -> ModelPrLandingGoalJudged:
    fields: dict[str, Any] = {
        "correlation_id": UUID(int=1),
        "repository": _REPO,
        "pr_number": 7,
        "head_sha": _HEAD,
        "verdict": "admitted",
        "observed_at": _NOW,
        **change,
    }
    return ModelPrLandingGoalJudged(**fields)


@pytest.mark.parametrize(
    ("fact", "expected"),
    [
        (_fact(), None),
        (_fact(observed_at=_NOW - _MAX), None),
        (None, "goal_unknown: judgment_missing"),
        (_fact(repository="example-org/other-repo"), "goal_unknown: other_subject"),
        (_fact(pr_number=8), "goal_unknown: other_subject"),
        (_fact(head_sha="2" * 40), "goal_unknown: other_head"),
        (
            _fact(observed_at=_NOW + timedelta(seconds=1)),
            "goal_unknown: from_future",
        ),
        (
            _fact(observed_at=_NOW - _MAX - timedelta(microseconds=1)),
            "goal_unknown: too_old",
        ),
        (_fact(verdict="held", reason="out of scope"), "goal_held: out of scope"),
    ],
)
def test_goal_at_write_rule(
    fact: ModelPrLandingGoalJudged | None, expected: str | None
) -> None:
    decision = decide_goal(
        fact, _HEAD, repository=_REPO, pr_number=7, now=_NOW, max_age=_MAX
    )
    assert decision.reason_text == expected
