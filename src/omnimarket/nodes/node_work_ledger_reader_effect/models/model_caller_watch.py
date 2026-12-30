# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Settings of the reader process's watch on its caller."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelCallerWatchSettings(BaseModel):
    """How often the reader looks for its caller, read from the contract's ``caller_watch``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    poll_seconds: float = Field(gt=0)
    bound_env: str
    bound_margin_seconds: float = Field(gt=0)
    bound_margin_max_fraction: float = Field(gt=0, le=1)
