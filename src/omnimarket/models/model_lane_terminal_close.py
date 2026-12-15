# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Command and result models for the lane terminal close sweep (OMN-27494)."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ModelLaneTerminalCloseCommand(BaseModel):
    """Request to close open CLAIMs for finished lanes."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: str
    since: datetime
    receipts_dir: Path
    write: bool


class ModelLaneTerminalCloseResult(BaseModel):
    """Outcome of a terminal close sweep pass. ``closes`` holds ``lane|claim|outcome|reason``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    status: Literal["completed", "failed"] = "completed"
    would_close: int = 0
    closed: int = 0
    closes: tuple[str, ...] = Field(default_factory=tuple)
    error: str = ""


__all__ = [
    "ModelLaneTerminalCloseCommand",
    "ModelLaneTerminalCloseResult",
]
