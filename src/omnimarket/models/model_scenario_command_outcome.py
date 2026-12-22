# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The outcome of one command a delegation readiness scenario runs: exit status and both output streams."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class ModelCommandOutcome(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    returncode: int
    stdout: str = ""
    stderr: str = ""
