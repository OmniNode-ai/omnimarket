# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The landing controller's tick as a step of the landing pass (OMN-27594).

The controller's installer, on a lab host whose scheduler is Temporal, writes the tick command: the argument vector,
environment and working directory its launchd job would have, and the commands that run before each tick. The
``controller-tick`` step reads it, runs one tick and answers the receipt the tick wrote.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelLandingControllerTickCommand(BaseModel):
    """``tick_command.json`` as the controller's installer writes it; keys this step does not read are kept out."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    argv: tuple[str, ...] = Field(min_length=1)
    env: dict[str, str]
    cwd: str = Field(min_length=1)
    state_dir: str = Field(min_length=1)
    stdout: str = ""
    stderr: str = ""
    before: tuple[tuple[str, ...], ...] = ()
    # Host env files (the store login) read at run time; a variable ``env`` declares wins over a file's.
    env_files: tuple[str, ...] = ()


class ModelLandingControllerTickReading(BaseModel):
    """What one tick left: its exit code, the newest receipt line it wrote (empty when none) and failed before steps."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    exit_code: int
    receipt_json: str = ""
    before_failed: int = Field(default=0, ge=0)
