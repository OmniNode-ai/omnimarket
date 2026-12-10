# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The audit event as the fold takes it, the row it makes and the applied event (OMN-26316).

``audited_at`` is the audit's own time and the only ordering authority: the writer's upsert refuses a write that is not
newer than the stored row, in the conflict arm's WHERE.
"""

from __future__ import annotations

from datetime import datetime
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from omnimarket.models.model_required_contexts_row import ModelRequiredContextsRow


class ModelRequiredContextsEntry(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    repo: str = Field(min_length=1)
    branch: str = Field(min_length=1)
    contexts: tuple[str, ...]


class ModelRequiredContextsAuditEvent(BaseModel):
    """The slice of the branch-protection-audited event this projection reads; the other fields are the audit's own."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    audited_at: datetime
    required_contexts: tuple[ModelRequiredContextsEntry, ...] = ()

    @model_validator(mode="after")
    def _audited_at_carries_a_timezone(self) -> Self:
        if self.audited_at.utcoffset() is None:
            msg = "audited_at must carry a timezone"
            raise ValueError(msg)
        return self


class ModelRequiredContextsProjectionResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    audited_at: datetime
    rows: tuple[ModelRequiredContextsRow, ...]


class ModelRequiredContextsProjectionApplied(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    audited_at: datetime
    rows_upserted: int
    rows_refused: int


__all__ = [
    "ModelRequiredContextsAuditEvent",
    "ModelRequiredContextsEntry",
    "ModelRequiredContextsProjectionApplied",
    "ModelRequiredContextsProjectionResult",
    "ModelRequiredContextsRow",
]
