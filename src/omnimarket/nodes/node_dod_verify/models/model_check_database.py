# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Request and result of the offered-database decision (OMN-28680)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelCheckDatabaseRequest(BaseModel):
    """One command check and the contract's settings."""

    # The contract section also names the handler, which is not a field here.
    model_config = ConfigDict(frozen=True, extra="ignore")

    command: str
    variable_prefix: str = Field(..., min_length=1)
    server_host: str = Field(..., min_length=1)
    server_directories: tuple[str, ...]


class ModelCheckDatabaseResult(BaseModel):
    """The shell to run in place of the command; the command itself if none is asked."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    script: str
