# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The answer to one lane stall event: one ledger MSG, or none for a repeat (OMN-19998)."""

from __future__ import annotations

from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class EnumLaneStallOutcome(StrEnum):
    NOTICED = "noticed"
    DUPLICATE = "duplicate"
    PUBLISH_FAILED = "publish_failed"


class ModelLaneStallNoticed(BaseModel):
    """Outcome of one lane stall event; ``request_id`` names the ledger append request."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    outcome: EnumLaneStallOutcome
    lane: str
    request_id: UUID
    row: str = ""
    error: str | None = None
