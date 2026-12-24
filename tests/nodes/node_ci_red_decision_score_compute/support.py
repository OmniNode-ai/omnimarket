# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Row builders shared by the score node's tests."""

from __future__ import annotations

from omnimarket.enums.enum_ci_red_trial_class import EnumCiRedTrialClass
from omnimarket.nodes.node_ci_red_decision_score_compute.models.model_ci_red_decision_score_request import (
    EnumCiRedPredictionStatus,
    EnumCiRedSplit,
    ModelCiRedEligibleCheck,
    ModelCiRedPrediction,
)

SHARED = EnumCiRedTrialClass.SHARED_CAUSE
FLAKY = EnumCiRedTrialClass.FLAKY_OR_BASE
REAL = EnumCiRedTrialClass.REAL_FAILURE


def check(
    key: str,
    component: str,
    controller: EnumCiRedTrialClass | None,
    resolved: EnumCiRedTrialClass | None = None,
    split: EnumCiRedSplit = EnumCiRedSplit.HELD_OUT,
) -> ModelCiRedEligibleCheck:
    return ModelCiRedEligibleCheck(
        key=key,
        component_id=component,
        split=split,
        controller_label=controller,
        resolved_label=resolved,
    )


def predicted(
    key: str, top: EnumCiRedTrialClass, probability: float
) -> ModelCiRedPrediction:
    rest = (1.0 - probability) / 2
    return ModelCiRedPrediction(
        key=key,
        status=EnumCiRedPredictionStatus.PREDICTED,
        probabilities={
            c: probability if c is top else rest for c in EnumCiRedTrialClass
        },
    )


def unanswered(key: str, status: EnumCiRedPredictionStatus) -> ModelCiRedPrediction:
    return ModelCiRedPrediction(key=key, status=status, probabilities=None)
