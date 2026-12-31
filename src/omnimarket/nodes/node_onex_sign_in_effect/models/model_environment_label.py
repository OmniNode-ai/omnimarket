# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the environment label of one onex command is made from, and the label (OMN-27629 AC3)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

__all__ = ["ModelEnvironmentLabel", "ModelEnvironmentLabelRequest"]


class ModelEnvironmentLabelRequest(BaseModel):
    """The command's words after the environment flags, and who reads its messages."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    words: tuple[str, ...]
    person_reads: bool


class ModelEnvironmentLabel(BaseModel):
    """The line to show above the command's output; empty for none."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    line: str = ""
