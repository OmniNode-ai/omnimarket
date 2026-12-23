# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed request, result, policy and settings overlay of the hand-over check."""

from __future__ import annotations

from enum import StrEnum
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field


class EnumHandoverVerdict(StrEnum):
    READY = "READY"
    NOT_READY = "NOT-READY"
    CANNOT_CHECK = "CANNOT-CHECK"


class ModelRsdHandoverCheckRequest(BaseModel):
    """The ticket, the job's worktree, the base ref, and the limits the caller resolved."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: UUID = Field(default_factory=uuid4)
    ticket: str = Field(pattern=r"^OMN-[0-9]+$")
    worktree: str
    base: str
    time_limit_s: float = Field(gt=0)
    output_tail_lines: int = Field(gt=0)


class ModelRsdHandoverCheckResult(BaseModel):
    """One verdict. NOT-READY names a failing item; CANNOT-CHECK names what refused."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: UUID
    verdict: EnumHandoverVerdict
    item: str = ""
    why: str = ""
    tail: str = ""
    notes: tuple[str, ...] = ()

    @property
    def line(self) -> str:
        if self.verdict is EnumHandoverVerdict.NOT_READY:
            return f"RSD-HANDOVER NOT-READY item={self.item}"
        if self.verdict is EnumHandoverVerdict.CANNOT_CHECK:
            return f"RSD-HANDOVER CANNOT-CHECK why={self.why}"
        return "RSD-HANDOVER READY"


class ModelRsdHandoverCheckPolicy(BaseModel):
    """The contract's defaults: the time limit and the overlay that overrides it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    time_limit_s: float = Field(gt=0)
    overlay_id: str
    output_tail_lines: int = Field(gt=0)


class ModelRsdHandoverCheckOverlay(BaseModel):
    """The settings store's override of the hand-over check."""

    model_config = ConfigDict(extra="forbid")

    schema_version: int = 1
    time_limit_s: float | None = Field(default=None, gt=0)
