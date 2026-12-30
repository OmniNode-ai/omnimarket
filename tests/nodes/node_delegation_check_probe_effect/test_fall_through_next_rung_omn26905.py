# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26905 AC3: when the first local rung does not answer, routing falls through to the next rung and names it."""

from __future__ import annotations

from typing import Literal

import pytest

from omnimarket.handlers.routing.delegation_check_responder_chain import (
    ModelChainResolution,
    ModelResponderAttempt,
)
from omnimarket.nodes.node_delegation_check_probe_effect.handlers.grade_delegation_checks import (
    grade_fall_through,
)
from omnimarket.nodes.node_delegation_check_probe_effect.models.model_delegation_check_probe import (
    ModelDelegateObservation,
)

pytestmark = pytest.mark.unit


def _resolution(local_outcome: Literal["unusable-by-override"]) -> ModelChainResolution:
    return ModelChainResolution(
        tier="openrouter",
        attempts=(
            ModelResponderAttempt(tier="local", outcome=local_outcome),
            ModelResponderAttempt(tier="openrouter", outcome="advanced-to-tier"),
        ),
    )


def _obs(answered_by: str) -> ModelDelegateObservation:
    return ModelDelegateObservation(
        rc=0,
        receipt_tier=answered_by,
        attempt_tiers=("local", "openrouter"),
        accepted_last=True,
    )


def test_unreachable_first_local_rung_falls_through_to_openrouter() -> None:
    clauses = {
        c.name: c
        for c in grade_fall_through(
            _obs("openrouter"), _resolution("unusable-by-override")
        )
    }
    assert all(c.ok for c in clauses.values()), clauses
    assert "openrouter" in clauses["fall_through_openrouter_answered"].detail


def test_a_task_the_next_rung_did_not_answer_is_refused() -> None:
    clauses = grade_fall_through(_obs("local"), _resolution("unusable-by-override"))
    assert not all(c.ok for c in clauses)
