# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What a forwarder asks to have put on disk, and what was (OMN-28013)."""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, ConfigDict


class ModelSyncWrittenFiles(BaseModel):
    """The files a caller wrote and the folders that name them."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    files: tuple[Path, ...]
    folders: tuple[Path, ...]


class ModelSyncWrittenFilesResult(BaseModel):
    """How many files and folders were flushed."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    files: int
    folders: int


__all__ = ["ModelSyncWrittenFiles", "ModelSyncWrittenFilesResult"]
