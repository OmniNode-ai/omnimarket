# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""Preserve source timing on both complete captures and refusals."""

from enum import StrEnum
from typing import Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, model_validator

from omnimarket.models.rsd_delivery.model_evidence_reading import ModelSourceReading
from omnimarket.models.rsd_delivery.model_evidence_record import ModelEvidenceRecord


class EnumEvidenceRefusal(StrEnum):
    MISSING_HEAD_OR_BASE = "missing_head_or_base"
    INVALID_MERGE = "invalid_merge"
    UNKNOWN_STATE = "unknown_state"
    PROJECTION_HEAD_MISSING = "projection_head_missing"
    WRONG_PROJECTION_SUBJECT = "wrong_projection_subject"
    SUBJECT_CHANGED = "subject_changed"
    PROJECTION_DISAGREES = "projection_disagrees"
    OPEN_PR_FACTS_UNREAD = "open_pr_facts_unread"
    OPEN_PR_FACTS_DISAGREE = "open_pr_facts_disagree"
    TICKET_UNREAD = "ticket_unread"
    IDENTITY_UNREAD = "identity_unread"
    POLICY_UNREAD = "policy_unread"
    ROLLUP_UNREAD = "rollup_unread"


class ModelEvidenceSource(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)
    name: str
    reading: ModelSourceReading


class ModelRsdDeliveryEvidenceResult(BaseModel):
    """The compute node accepts only a record. Refusals remain visible to its caller."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)
    correlation_id: UUID
    repo: str
    number: int
    sources: tuple[ModelEvidenceSource, ...]
    record: ModelEvidenceRecord | None
    refusal: EnumEvidenceRefusal | None

    @model_validator(mode="after")
    def check_subject(self) -> Self:
        if not self.sources or len({s.name for s in self.sources}) != len(self.sources):
            raise ValueError("missing or duplicate source observations")
        if self.record is None:
            if self.refusal is None:
                raise ValueError("an absent record requires a refusal")
        elif self.refusal is not None or (self.record.repo, self.record.number) != (
            self.repo,
            self.number,
        ):
            raise ValueError("record conflicts with request or refusal")
        return self
