# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The shortest answer worth asking a local model server for, as a settings record (OMN-23885)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelSmallestAnswer(BaseModel):
    """The room for an answer below which a prompt is refused instead of answered cut off."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    smallest_answer_tokens: int = Field(strict=True, ge=1)


__all__ = ["ModelSmallestAnswer"]
