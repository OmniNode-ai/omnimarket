# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Request and result of one read of the PR watcher's merges (OMN-27597)."""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field


class ModelWatcherMergeFeedRequest(BaseModel):
    """One read of the watcher's state file."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    state_path: Path


class ModelWatcherMergeFeedResult(BaseModel):
    """What one read did: merges read, events published, requests started, merges skipped."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    read: int = Field(ge=0)
    pr_merged_published: int = Field(ge=0)
    build_requested: int = Field(ge=0)
    already_sent: int = Field(ge=0)
    unreadable: int = Field(
        default=0, ge=0, description="Merge rows that were not a merge."
    )


__all__ = ["ModelWatcherMergeFeedRequest", "ModelWatcherMergeFeedResult"]
