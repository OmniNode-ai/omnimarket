# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What one declared Mac command did when the runner port ran it (OMN-27861)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

__all__: list[str] = ["ModelMacStepRunOutcome"]


class ModelMacStepRunOutcome(BaseModel):
    """The exit code and the combined output of one run."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    exit_code: int
    output: str = ""
