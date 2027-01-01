# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The read of the pass that holds the fill lock (OMN-27592)."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from pydantic import BaseModel, ConfigDict


class ModelLabFillPassHolderRequest(BaseModel):
    """The state directory of the lock and the time the holder's age is counted to."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    state_dir: Path
    now: datetime


class ModelLabFillPassHolder(BaseModel):
    """What the holder recorded; ``recorded`` is false when it left nothing readable."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    recorded: bool
    pid: int | None = None
    started_at: datetime | None = None
    age_s: int | None = None
    step: str = ""
    #: The same facts as ``key=value`` cells for a refusal.
    cells: str = "holder=unrecorded"
