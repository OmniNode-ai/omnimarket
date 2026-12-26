# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One open ledger HOLD, shared by the arm decision and the ready limit (OMN-27100)."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class ModelPrLandingLedgerHold(BaseModel):
    """One open HOLD entity of the ledger projection, as its opening row states it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    hold_id: str = Field(..., min_length=1, description="The row's id= cell.")
    repo: str | None = Field(default=None, description="The repo= cell.")
    pr: str | None = Field(default=None, description="The pr= cell, as written.")
    surface: str | None = Field(default=None, description="The surface= cell.")
    until_at: datetime | None = Field(default=None, description="The until= cell.")
    raw_row: str = Field(
        default="", description="The opening row's first line ('' when unread)."
    )


__all__ = ["ModelPrLandingLedgerHold"]
