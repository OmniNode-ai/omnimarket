# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the sweep read in one folder of an ended lane and what became of it."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.models.lane_closeout.enum_lane_folder_kind import EnumLaneFolderKind
from omnimarket.models.lane_closeout.enum_lane_folder_state import (
    EnumLaneFolderState,
)
from omnimarket.models.lane_closeout.enum_lane_folder_word import EnumLaneFolderWord


class ModelLaneCloseoutFolderOutcome(BaseModel):
    """One folder: its kind, what was read, the word, where it was saved and why it stayed."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    role: str
    path: str
    kind: EnumLaneFolderKind
    word: EnumLaneFolderWord
    state: EnumLaneFolderState
    readable: bool
    changed: int | None = None
    untracked: int | None = None
    unpushed: int | None = None
    unsaved_files: int | None = None
    throwaway_files: int = 0
    secret_files: int = 0
    saved_path: str = ""
    saved_digest: str = Field(default="", description="sha256 of the saved copy.")
    reason: str = Field(
        default="", description="Why the folder stayed; empty when it was removed."
    )
