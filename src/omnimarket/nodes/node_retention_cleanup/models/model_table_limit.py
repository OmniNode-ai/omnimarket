# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One table's limit as the settings store holds it (OMN-28366)."""

from __future__ import annotations

from pathlib import PurePosixPath

from pydantic import BaseModel, ConfigDict, Field, field_validator


class ModelTableLimit(BaseModel):
    """What may leave a table and how large it may grow. An unset field permits nothing.

    Rows older than ``keep_days`` may be removed, and only with all three archive fields set: an existing absolute folder,
    the age recipient the rows are encrypted to, and the name of the secret that holds the matching identity, which reads
    each archive back before the removal is committed. ``max_bytes`` raises the growth alarm and removes nothing.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    keep_days: int | None = Field(default=None, ge=1)
    max_bytes: int | None = Field(default=None, ge=1)
    archive_dir: str = ""
    archive_recipient: str = ""
    archive_identity_ref: str = ""

    @field_validator("archive_dir")
    @classmethod
    def _absolute_folder(cls, folder: str) -> str:
        path = PurePosixPath(folder)
        if folder and (
            not path.is_absolute() or ".." in path.parts or folder != str(path)
        ):
            raise ValueError(
                "the archive folder must be a normalised absolute path with no .. segment"
            )
        return folder
