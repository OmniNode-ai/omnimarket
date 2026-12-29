# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The pieces of context in a question of the generation loop, and what a paired trial measured (OMN-13651)."""

from __future__ import annotations

from omnibase_core.enums.enum_context_factor import EnumContextFactor
from pydantic import BaseModel, ConfigDict, Field

_FROZEN = ConfigDict(frozen=True, extra="forbid")

# A stored row whose validity scope starts with this holds a paired score, not a plain success rate.
PAIRED_SCOPE_PREFIX = "paired:"


class ModelPieceSource(BaseModel):
    """The file and commit a piece was read from. Empty values are refused by the loop, before any call."""

    model_config = _FROZEN

    source_artifact: str = ""
    source_commit: str = ""


class ModelSuppliedPiece(ModelPieceSource):
    """An optional piece the caller offers to a run."""

    factor: EnumContextFactor
    content: str = Field(min_length=1)
    piece_id: str = Field(
        default="",
        description="A rule's id where it has one; else its content hash names it.",
    )


class ModelContextPiece(BaseModel):
    """One piece of a question that was sent: its kind, the hash of its content and its source."""

    model_config = _FROZEN

    factor: EnumContextFactor
    content_hash: str = Field(min_length=1)
    source_artifact: str = Field(min_length=1)
    source_commit: str = Field(min_length=1)


class ModelStoredPieceScore(BaseModel):
    """The columns of one capsule store row that the loop reads."""

    model_config = _FROZEN

    factor: EnumContextFactor
    source_artifact: str = Field(min_length=1)
    source_commit: str = Field(min_length=1)
    success_rate: float = Field(ge=0.0, le=1.0)
    validity_scope: str = Field(min_length=1)


class ModelArmResult(BaseModel):
    """One task in one arm of a trial, judged by the contract's checks."""

    model_config = _FROZEN

    passed: bool
    model: str
    cost_usd: float = Field(default=0.0, ge=0.0)


__all__ = [
    "PAIRED_SCOPE_PREFIX",
    "ModelArmResult",
    "ModelContextPiece",
    "ModelPieceSource",
    "ModelStoredPieceScore",
    "ModelSuppliedPiece",
]
