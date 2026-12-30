# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The tree one dod_verify command check runs in (OMN-25856)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelCheckTreeRequest(BaseModel):
    """The directory a check resolved to, and where this run may put a copy."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    run_cwd: str | None
    #: The command, read for the sibling trees it reaches as ``../<name>``.
    command: str = ""
    run_token: str = Field(min_length=1)
    scratch_root: str = Field(min_length=1)


class ModelCheckTree(BaseModel):
    """Where the check runs, or why it does not."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    run_cwd: str | None
    refusal: str | None = None
    source_root: str | None = None
    copy_root: str | None = None
    #: The folder to remove once the check has ended.
    remove_dir: str | None = None
