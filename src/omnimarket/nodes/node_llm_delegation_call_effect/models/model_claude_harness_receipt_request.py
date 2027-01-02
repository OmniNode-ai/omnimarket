# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Transient measurements of a Claude Code child, for local receipt parsing only."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelClaudeHarnessReceiptRequest(BaseModel):
    """The process runner owns timing. Raw output must stay local to the parser."""

    model_config = ConfigDict(
        frozen=True, extra="forbid", strict=True, hide_input_in_errors=True
    )

    stdout: str = Field(repr=False, exclude=True)
    exit_code: int | None
    wall_seconds: float = Field(ge=0, allow_inf_nan=False)
    glm: bool
