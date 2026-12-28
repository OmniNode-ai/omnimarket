# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Output of the red-check decision score."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict

from omnimarket.enums.enum_ci_red_trial_class import EnumCiRedTrialClass


class EnumCiRedClassStatus(StrEnum):
    PASSED = "passed"
    NOT_PASSED = "not_passed"
    UNDECIDED = "undecided"


class EnumCiRedThresholdSource(StrEnum):
    SUPPLIED = "supplied"
    CALIBRATION_SPLIT = "calibration_split"
    NONE_QUALIFIES = "none_qualifies"


class EnumCiRedCalibrationRefusal(StrEnum):
    BELOW_SAMPLE_FLOOR = "below_sample_floor"


class ModelCiRedRate(BaseModel):
    """A ratio with its counts and its cluster-bootstrap 95% interval."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    numerator: int
    denominator: int
    value: float | None
    ci_low: float | None
    ci_high: float | None


class ModelCiRedClassScore(BaseModel):
    """One class, by controller label, over the held-out rows."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    trial_class: EnumCiRedTrialClass
    examples: int
    status: EnumCiRedClassStatus
    agreement: ModelCiRedRate
    confident_agreement: ModelCiRedRate
    resolved_accuracy: ModelCiRedRate
    resolution_rate: ModelCiRedRate


class ModelCiRedChangedCase(BaseModel):
    """A row where the model's class differs from the controller's."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    key: str
    controller_label: EnumCiRedTrialClass
    model_class: EnumCiRedTrialClass
    probability: float
    confident: bool
    resolved_label: EnumCiRedTrialClass | None


class ModelCiRedBaselineScore(BaseModel):
    """A baseline on the same items; confident_agreement is over the model's confident rows."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    predicted_class: EnumCiRedTrialClass | None
    agreement: ModelCiRedRate
    confident_agreement: ModelCiRedRate
    resolved_accuracy: ModelCiRedRate


class ModelCiRedReliabilityBin(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    lower: float
    upper: float
    count: int
    mean_probability: float | None
    observed_frequency: float | None


class ModelCiRedCalibration(BaseModel):
    """Calibration against resolved labels; every metric is absent below the sample floor."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    sample_count: int
    minimum_samples: int
    refusal: EnumCiRedCalibrationRefusal | None = None
    brier_score: float | None = None
    per_class_ece: dict[EnumCiRedTrialClass, float] | None = None
    reliability_diagram: (
        dict[EnumCiRedTrialClass, tuple[ModelCiRedReliabilityBin, ...]] | None
    ) = None


class ModelCiRedDecisionScoreReport(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    threshold: float | None
    threshold_source: EnumCiRedThresholdSource
    calibration_predictions_sha256: str | None
    result_defined: bool
    eligible_count: int
    confident_count: int
    refused_count: int
    pending_count: int
    coverage: ModelCiRedRate
    agreement: ModelCiRedRate
    confident_agreement: ModelCiRedRate
    resolved_accuracy: ModelCiRedRate
    by_class: tuple[ModelCiRedClassScore, ...]
    would_have_changed: tuple[ModelCiRedChangedCase, ...]
    baselines: tuple[ModelCiRedBaselineScore, ...]
    calibration: ModelCiRedCalibration


__all__: list[str] = [
    "EnumCiRedCalibrationRefusal",
    "EnumCiRedClassStatus",
    "EnumCiRedThresholdSource",
    "ModelCiRedBaselineScore",
    "ModelCiRedCalibration",
    "ModelCiRedChangedCase",
    "ModelCiRedClassScore",
    "ModelCiRedDecisionScoreReport",
    "ModelCiRedRate",
    "ModelCiRedReliabilityBin",
]
