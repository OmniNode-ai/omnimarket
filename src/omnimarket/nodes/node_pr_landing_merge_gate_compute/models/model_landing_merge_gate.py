# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The facts, the refusal and the next memory of one merge candidate."""

from __future__ import annotations

from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class EnumLandingMergeRefusal(StrEnum):
    """Which hold refused the merge."""

    STRICT_BASE = "strict_base"
    MEMOIZED = "memoized"
    LAB_LINE = "lab_line"
    CRITERIA = "criteria"


class ModelLandingMergeMemo(BaseModel):
    """A refusal kept from an earlier tick, valid while the inputs keep the same key."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    key: str
    detail: str
    at: str
    tick: int = 0


class ModelLandingLabProof(BaseModel):
    """What was read of the proof lines of the pull request."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    read: bool = Field(description="False when the proof lines could not be read")
    exempt: bool = Field(
        default=False, description="a bot's PR, or a recorded proof at this head"
    )
    heads_named: tuple[str, ...] = ()


class ModelLandingMergeGateRequest(BaseModel):
    """One merge candidate of a tick. The clock and every read are the caller's."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: UUID
    subject: str
    head_sha: str = Field(min_length=7)
    now: str
    tick: int = 0
    strict_base: str = Field(
        default="", description="repo:base when the base requires up to date heads"
    )
    merged_bases: tuple[str, ...] = Field(
        default=(), description="strict bases this tick already moved"
    )
    refusal_key: str = Field(
        default="",
        description="digest of the inputs a refusal depends on; empty keeps none",
    )
    memo: ModelLandingMergeMemo | None = None
    lab_proof: ModelLandingLabProof
    criteria_hold: str = Field(
        default="", description="why the criteria check holds the merge, or empty"
    )


class ModelLandingMergeGateResult(BaseModel):
    """No refusal means the merge write is made at ``head_sha``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: UUID
    subject: str
    head_sha: str
    refusal: EnumLandingMergeRefusal | None = None
    detail: str = ""
    remember: ModelLandingMergeMemo | None = None

    @property
    def merge(self) -> bool:
        return self.refusal is None
