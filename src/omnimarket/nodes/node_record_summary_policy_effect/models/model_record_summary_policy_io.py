# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed request and receipt of the record-summary policy node (OMN-27664)."""

from __future__ import annotations

from enum import StrEnum
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from omnimarket.models.record_summary.model_record_summary_policy import (
    ModelRecordSummaryPolicyDocument,
    ModelVerdictRef,
)


class EnumPolicyOutcome(StrEnum):
    WRITTEN = "written"
    POLICY_FOUND = "policy_found"
    POLICY_ABSENT = "policy_absent"
    WRONG_ENVIRONMENT = "wrong_environment"
    REFUSED_STALE_REVISION = "refused_stale_revision"
    REFUSED_UNAUTHORIZED = "refused_unauthorized"
    REFUSED_VERDICT_REF = "refused_verdict_ref"
    REFUSED_PRODUCTION_TARGET = "refused_production_target"
    REFUSED_LAB_FIRST = "refused_lab_first"
    STAGE_OFF = "stage_off"
    UNKNOWN_KIND = "unknown_kind"
    SOURCE_ONLY = "source_only"
    DISPATCHED = "dispatched"


class ModelRecordSummaryPolicyRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    operation: Literal["write", "read", "resolve"]
    principal: str | None = None
    document: ModelRecordSummaryPolicyDocument | None = None
    expected_revision: int | None = Field(default=None, ge=0)
    verdict_ref: ModelVerdictRef | None = None
    kind: str | None = None
    consumer: str | None = None
    record_text: str | None = None

    @model_validator(mode="after")
    def _operation_has_its_fields(self) -> Self:
        if self.operation == "write" and (
            self.document is None
            or self.principal is None
            or self.expected_revision is None
        ):
            raise ValueError(
                "a write needs a principal, a document and expected_revision"
            )
        if self.operation == "resolve" and (
            self.kind is None or self.consumer is None or self.record_text is None
        ):
            raise ValueError("a resolve needs kind, consumer and record_text")
        return self


class ModelRecordSummaryPolicyReceipt(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    outcome: EnumPolicyOutcome
    detail: str = ""
    revision: int | None = None
    behavior_hash: str | None = None
    document: ModelRecordSummaryPolicyDocument | None = None
    strategy: str | None = None
    backend_id: str | None = None
    client_calls: int = 0
    rows_changed: int = 0
