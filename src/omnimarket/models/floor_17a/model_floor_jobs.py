# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the front page says about the last day's jobs and today's merges (OMN-26662)."""

from __future__ import annotations

from pydantic import AwareDatetime, BaseModel, ConfigDict


class ModelFloorJobs(BaseModel):
    """Jobs counted once each: the newest end of each lane, and the lanes claimed, over the window before the read."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    read_at: AwareDatetime
    window_hours: int
    outcomes: tuple[tuple[str, int], ...] = ()
    claimed: int = 0
    claimed_rsd: int = 0


class ModelFloorMergedToday(BaseModel):
    """Today's merges from the floor record, and how many of them are seen running."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    read_at: AwareDatetime
    merged: int
    seen_running: int
    evidence_unread: bool
