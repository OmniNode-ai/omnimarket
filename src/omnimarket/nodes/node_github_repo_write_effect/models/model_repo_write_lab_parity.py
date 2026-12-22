# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""How much of a changed-file list GitHub returns (OMN-18257).

Read from the contract's ``lab_parity`` block. Where a repository keeps its
manifest is a deployment value and lives in the node's overlay.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelRepoWriteLabParity(BaseModel):
    """The limits past which a changed-file list counts as cut short."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    compare_files: int = Field(gt=0)
    pull_files: int = Field(gt=0)
    pull_file_pages: int = Field(gt=0)


__all__: list[str] = ["ModelRepoWriteLabParity"]
