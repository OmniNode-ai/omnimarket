# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The report node's request, rows, report and overlay."""

import datetime as dt
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.models.ci_red_shadow import (
    EnumCiRedShadowDecider,
    EnumCiRedTrialClass,
    ModelCiRedAttempt,
)


class EnumCiRedShadowRowStatus(StrEnum):
    AGREED = "agreed"
    DISAGREED = "disagreed"
    PENDING = "pending"
    REFUSED = "refused"
    NO_PREDICTION = "no_prediction"


class ModelCiRedSnapshotAttempt(ModelCiRedAttempt):
    """One eligible failed check attempt of the day's snapshot, with what the controller has said so far."""

    controller_label: EnumCiRedTrialClass | None = None
    resolved_label: EnumCiRedTrialClass | None = None


class ModelCiRedShadowReportRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    report_date: dt.date
    attempts: tuple[ModelCiRedSnapshotAttempt, ...]


class ModelCiRedShadowReportOverlay(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    projection_path: str = Field(
        default="~/.local/state/omni/ci-red-shadow/projection.sqlite", min_length=1
    )
    case_link_template: str = Field(
        default="{repo}/pull/{pr}/commits/{head_sha}", min_length=1
    )


class ModelCiRedShadowProjected(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    record_key: str
    applied: bool


class ModelCiRedShadowRow(ModelCiRedSnapshotAttempt):
    decider: EnumCiRedShadowDecider
    predicted_class: EnumCiRedTrialClass | None = None
    confident: bool = False
    status: EnumCiRedShadowRowStatus


class ModelCiRedShadowClassAgreement(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    label: EnumCiRedTrialClass
    compared: int
    agreed: int


class ModelCiRedShadowChangedCase(ModelCiRedSnapshotAttempt):
    predicted_class: EnumCiRedTrialClass
    link: str


class ModelCiRedShadowReport(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    report_date: dt.date
    eligible: int
    compared: int
    agreed: int
    disagreed: int
    pending: int
    refused: int
    no_prediction: int
    confident: int
    confident_compared: int
    confident_agreed: int
    confident_resolved: int
    confident_correct: int
    by_class: tuple[ModelCiRedShadowClassAgreement, ...]
    changed_cases: tuple[ModelCiRedShadowChangedCase, ...]
    rows: tuple[ModelCiRedShadowRow, ...]
    markdown: str
    status_row: str
