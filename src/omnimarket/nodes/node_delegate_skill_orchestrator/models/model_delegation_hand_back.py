# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What a stopping runtime leaves for the next one about a run it was in (OMN-28148)."""

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class ModelDelegationHandBack(BaseModel):
    """What one run had already done when a stop interrupted it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    executed_ms: int = Field(
        ge=0, description="Execution time used so far, across every take of the run."
    )
    queue_wait_ms: int | None = Field(
        default=None, ge=0, description="Publish to first pickup, when it was measured."
    )
    handed_back_at: datetime
