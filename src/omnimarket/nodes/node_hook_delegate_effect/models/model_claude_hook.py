# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One run of the Claude Code prompt hook (OMN-26620 AC98)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.nodes.node_hook_delegate_effect.models.model_prompt_delegate import (
    ModelHistoryReceipt,
)


class ModelClaudeHookRequest(BaseModel):
    """What Claude Code sent and what the machine's switches say."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    payload: str = Field(description="The hook's stdin, as Claude Code wrote it.")
    switch_on: bool = Field(description="The delegation hooks' switch bit.")
    muted: bool = Field(default=False, description="A kill switch variable is set.")
    session_id_fallback: str = ""
    timeout_seconds: float = Field(gt=0, description="The delegation's time limit.")


class ModelClaudeHookResult(BaseModel):
    """The hook's whole stdout and its log lines, which never hold the prompt."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    stdout: str = ""
    log_lines: tuple[str, ...] = ()
    receipt: ModelHistoryReceipt | None = None
