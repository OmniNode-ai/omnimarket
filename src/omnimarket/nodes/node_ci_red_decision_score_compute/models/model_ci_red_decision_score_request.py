# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Input of the red-check decision score: every eligible check, the model's predictions and the threshold."""

from __future__ import annotations

import math
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, model_validator

from omnimarket.enums.enum_ci_red_trial_class import EnumCiRedTrialClass


class EnumCiRedSplit(StrEnum):
    CALIBRATION = "calibration"
    HELD_OUT = "held_out"


class EnumCiRedPredictionStatus(StrEnum):
    PREDICTED = "predicted"
    REFUSED = "refused"
    PENDING = "pending"


class ModelCiRedEligibleCheck(BaseModel):
    """One failed check attempt that must be counted, with whatever labels it has."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    key: str = Field(..., min_length=1)
    component_id: str = Field(
        ..., min_length=1, description="The PR-and-cause component the row belongs to."
    )
    split: EnumCiRedSplit
    controller_label: EnumCiRedTrialClass | None = None
    resolved_label: EnumCiRedTrialClass | None = None


class ModelCiRedPrediction(BaseModel):
    """The model's answer for one key; refused and pending answers carry no probabilities."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    key: str = Field(..., min_length=1)
    status: EnumCiRedPredictionStatus
    probabilities: dict[EnumCiRedTrialClass, float] | None = None

    @model_validator(mode="after")
    def _validate_distribution(self) -> ModelCiRedPrediction:
        if self.status is not EnumCiRedPredictionStatus.PREDICTED:
            if self.probabilities is not None:
                raise ValueError("a refused or pending row carries no probabilities")
            return self
        values = self.probabilities
        if (
            values is None
            or set(values) != set(EnumCiRedTrialClass)
            or any(not math.isfinite(v) or not 0.0 <= v <= 1.0 for v in values.values())
            or not math.isclose(sum(values.values()), 1.0, abs_tol=1e-6)
        ):
            raise ValueError(
                "a predicted row carries one probability per class, summing to one"
            )
        return self


class ModelCiRedBaseline(BaseModel):
    """A second decider's recorded answers over the same keys, with its kind-to-class mapping."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(..., min_length=1)
    answers: dict[str, str]
    kind_to_class: dict[str, EnumCiRedTrialClass]


class ModelCiRedDecisionScoreRequest(BaseModel):
    """Score the held-out rows; an absent threshold is chosen from the calibration rows alone."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    eligible: tuple[ModelCiRedEligibleCheck, ...]
    predictions: tuple[ModelCiRedPrediction, ...]
    threshold: float | None = Field(default=None, ge=0.0, le=1.0)
    class_pass_bar: float = Field(
        ...,
        ge=0.0,
        le=1.0,
        description="Confident agreement and resolved accuracy a class needs to pass.",
    )
    baselines: tuple[ModelCiRedBaseline, ...] = ()

    @model_validator(mode="after")
    def _validate_keys(self) -> ModelCiRedDecisionScoreRequest:
        keys = {row.key for row in self.eligible}
        if len(keys) != len(self.eligible):
            raise ValueError("eligible keys must be unique")
        answered = [row.key for row in self.predictions]
        if len(set(answered)) != len(answered):
            raise ValueError("prediction keys must be unique")
        unknown = sorted(set(answered) - keys)
        if unknown:
            raise ValueError(f"prediction key is not an eligible check: {unknown[0]}")
        splits: dict[str, EnumCiRedSplit] = {}
        for row in self.eligible:
            if splits.setdefault(row.component_id, row.split) is not row.split:
                raise ValueError(f"component {row.component_id} spans two splits")
        return self


__all__: list[str] = [
    "EnumCiRedPredictionStatus",
    "EnumCiRedSplit",
    "ModelCiRedBaseline",
    "ModelCiRedDecisionScoreRequest",
    "ModelCiRedEligibleCheck",
    "ModelCiRedPrediction",
]
