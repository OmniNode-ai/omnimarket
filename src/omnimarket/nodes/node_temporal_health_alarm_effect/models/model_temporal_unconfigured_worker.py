# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One observation of a Temporal worker that the unit's supervisor could not or could serve (OMN-25981)."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ModelTemporalUnconfiguredWorkerRequest(BaseModel):
    """``serving`` false: the worker exited unconfigured; true: it has stayed up."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    module: str = Field(min_length=1)
    serving: bool
    read_at: datetime
    host: str
    state_dir: Path


class ModelTemporalUnconfiguredWorkerResult(BaseModel):
    """Which row, if any, the observation wrote."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    row_kind: Literal["none", "alarm", "recovery"] = "none"
    row: str = ""
    outcome: Literal["none", "appended", "unappended"] = "none"
    since: str = ""
    error: str = ""
