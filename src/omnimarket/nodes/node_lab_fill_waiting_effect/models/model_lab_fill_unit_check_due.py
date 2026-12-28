# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The event node_lab_fill_waiting_effect publishes per waiting unit (OMN-28431)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelLabFillUnitCheckDue(BaseModel):
    """One runtime tick asks whether one sent unit has waited past the stored limit."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    work_unit_id: str
    tick_now: int
    limit_seconds: int = Field(..., ge=1)


__all__: list[str] = ["ModelLabFillUnitCheckDue"]
