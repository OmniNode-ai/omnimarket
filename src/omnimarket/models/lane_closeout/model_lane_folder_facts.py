# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What was read about one folder of an ended lane, the input of the folder decision."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.models.lane_closeout.enum_lane_folder_kind import EnumLaneFolderKind


class ModelLaneFolderFacts(BaseModel):
    """Typed facts about one folder. A count that was not read is None, never zero."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: EnumLaneFolderKind
    readable: bool = Field(description="Everything in the folder could be read.")
    settings_complete: bool = Field(
        description="Every setting the folder rules need is declared."
    )
    live_process_inside: bool | None = Field(
        description="A process works inside the folder; None when the host cannot say."
    )
    held_by_other: bool = Field(
        description="A tree or folder of the same lane is kept, so this one stays too."
    )
    unsent_ledger_rows: bool = Field(
        description="A ledger outbox file in the folder holds rows."
    )
    secret_file_blocks: bool = Field(
        description="A file that can hold a secret is present and the folder must stay."
    )
    save_failed: bool = Field(
        description="Saving or reading back was tried and did not give a full copy."
    )
    too_large_to_save: bool = Field(
        description="The unsaved work is over the declared size."
    )
    changed: int | None = Field(ge=0, description="Changed tracked files of a tree.")
    untracked: int | None = Field(
        ge=0, description="Untracked files of a tree that are of no throwaway kind."
    )
    unpushed: int | None = Field(ge=0, description="Commits of a tree on no remote.")
    unsaved_files: int | None = Field(
        ge=0,
        description="Files of no throwaway kind that only this folder holds: ignored files of a tree, every file of a folder that is no tree.",
    )
    saved_and_read_back: bool = Field(
        description="A saved copy exists and gives every unsaved file byte for byte."
    )
