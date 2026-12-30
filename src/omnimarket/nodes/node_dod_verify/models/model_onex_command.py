# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A check command that calls ``onex``, before and after it is made runnable."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class ModelOnexCommandRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    command: str
    staged_path: str | None
    interpreter: str
    cwd: str | None = None


class ModelOnexCommandResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    command: str
    staged_path: str | None
