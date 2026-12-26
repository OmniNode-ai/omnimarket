# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One stored criterion verdict of one verification run (OMN-28271)."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.enums.enum_dod_criterion_verdict import EnumDodCriterionVerdict


class ModelDodCriterionRow(BaseModel):
    """Keyed on the run (ticket, correlation id, completion time) and criterion."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ticket_id: str = Field(..., min_length=1)
    criterion_label: str = Field(..., min_length=1)
    verdict: EnumDodCriterionVerdict = Field(...)
    evidence_id: str | None = Field(
        default=None, description="The check that gave the verdict, if any did."
    )
    correlation_id: UUID = Field(..., description="The run id.")
    contract_revision: UUID | None = Field(default=None)
    contract_commit_sha: str | None = Field(
        default=None, description="Git object id of the evaluated contract."
    )
    criteria_revision: str | None = Field(
        default=None, description="Revision of the criteria the contract accepted."
    )
    completed_at: datetime = Field(..., description="Run end, event time.")


__all__ = ["ModelDodCriterionRow"]
