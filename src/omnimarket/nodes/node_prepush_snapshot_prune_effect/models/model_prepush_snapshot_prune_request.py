# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The cache to prune, the entry to keep, and the clone whose worktree records to prune."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelPrepushSnapshotPruneRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    cache_root: str
    keep_entry: str
    root: str
    keep_newest: int = Field(default=10, gt=0)
