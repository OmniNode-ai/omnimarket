# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The question a reader asks and the answer it gets back (OMN-26316)."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ModelRequiredContextsQuery(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    repo: str = Field(min_length=1)
    branch: str = Field(min_length=1)


class ModelRequiredContextsAnswer(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    repo: str
    branch: str
    contexts: tuple[str, ...]
    # When the audit that produced these contexts ran; a reader judges staleness from it.
    audited_at: datetime
    source: Literal["projection"] = "projection"


__all__ = ["ModelRequiredContextsAnswer", "ModelRequiredContextsQuery"]
