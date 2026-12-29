# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The window dispatch the landing row of one change remembers (OMN-28609)."""

from __future__ import annotations

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class ModelPrLandingWindowMembership(BaseModel):
    """One dispatch made under a window. No stale recovery of the flight clears it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    window_number: int = Field(gt=0)
    dispatch_id: str = Field(min_length=1)
    correlation_id: UUID
    head_sha: str
    grant_revision: int = Field(gt=0)
    # None until the window row says how it ended. "uncertain" stays unsettled.
    outcome: Literal["merged", "unsent", "refused", "uncertain"] | None = None
    merge_commit_sha: str | None = None
    # The effect's answer was consumed while the window could not be read.
    answered: bool = False
