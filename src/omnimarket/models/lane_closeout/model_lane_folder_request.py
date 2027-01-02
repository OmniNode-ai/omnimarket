# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Request to read, save and possibly remove one folder of an ended lane."""

from __future__ import annotations

from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.models.lane_closeout.model_lane_closeout_sweep_settings import (
    ModelLaneCloseoutSweepSettings,
)


class ModelLaneFolderRequest(BaseModel):
    """One folder; ``remove`` false reads and saves only."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: UUID = Field(default_factory=uuid4)
    role: str = Field(description="worktree-folder, run-folder or context-folder.")
    lane: str
    run: str
    path: str = Field(description="Absolute path of the folder.")
    root: str = Field(description="The folder is removed only directly under this.")
    settings: ModelLaneCloseoutSweepSettings
    forbidden_save_roots: tuple[str, ...] = Field(
        description="Folders the saved copy may not lie in."
    )
    held_by_other: bool = False
    remove: bool = Field(description="False reads and saves; true also removes.")
