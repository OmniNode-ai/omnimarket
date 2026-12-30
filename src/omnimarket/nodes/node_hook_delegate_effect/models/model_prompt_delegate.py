# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The request and result of delegating one submitted Claude Code prompt (OMN-23413 AC33)."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class EnumPromptDelegateOutcome(StrEnum):
    """Only ANSWERED replaces Claude's turn; every other outcome passes the prompt to Claude."""

    ANSWERED = "answered"
    #: The model replied with the decline token: it cannot answer this prompt.
    DECLINED = "declined"
    EMPTY = "empty"
    SLASH_COMMAND = "slash_command"
    #: The prompt starts with "@claude".
    SKIPPED = "skipped"
    #: omniclaude's sensitivity gate kept the prompt local.
    SENSITIVE = "sensitive"
    #: The prompt carries a pasted image ("[Image #N]"), which only Claude sees.
    HAS_IMAGE = "has_image"
    #: Claude Code delivered something the user did not type (another session's
    #: message, a subagent's report, a task notification); it needs the session.
    NOT_FROM_USER = "not_from_user"
    #: An approval, a control word ("continue", "YES C1"), or a prompt of three
    #: words or fewer: it steers or leans on the session (operator 2026-11-15).
    CONTROL = "control"
    #: The prompt is not self-contained: it names a file, path, command, account,
    #: service or the user's machine, needs a tool, asks about live state, refers
    #: back to the conversation, or asks for nothing the allow-list delegates
    #: (OMN-23413 AC52). ``rule`` names which.
    NOT_SELF_CONTAINED = "not_self_contained"
    #: The prompt hook's switch is off (~/.onex/delegation.json).
    PAUSED = "paused"
    #: The delegation ran and gave no answer; ``detail`` names the hook outcome.
    NOT_ANSWERED = "not_answered"
    #: Not delegated so that no exchange is lost: no session id, a delegation
    #: already running, more waiting than one hand-over holds, or a damaged
    #: history. ``rule`` names which (OMN-28671).
    HELD = "held"


class EnumPromptExcerpt(StrEnum):
    """What became of the recent conversation sent with a delegated prompt."""

    SENT = "sent"
    #: No transcript, or no text turns in it.
    NONE = "none"
    #: The caller's sensitivity check flagged it (review 2026-11-15, R1).
    WITHHELD_SENSITIVE = "withheld_sensitive"
    #: The caller gave no sensitivity check, so it is never sent (fail closed, R3).
    WITHHELD_UNCHECKED = "withheld_unchecked"


class ModelHistoryReceipt(BaseModel):
    """What one prepared hand-over told, to be consumed once it is written out."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    session_id: str
    consumed: int = Field(description="Hand-overs consumed when this one was prepared.")
    exchanges: tuple[str, ...] = Field(
        description="Fingerprints of the exchanges it told, oldest first."
    )
    told: int = Field(
        default=0,
        ge=0,
        description="How far the last one is told; 0 when all of them ended.",
    )


class ModelPromptDelegateRequest(BaseModel):
    """One prompt from Claude Code's UserPromptSubmit hook and what omniclaude knows of it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    prompt: str = Field(description="The prompt as the user typed it.")
    session_id: str = ""
    transcript_path: str = Field(
        default="", description="Claude Code's transcript, for the recent conversation."
    )
    intent: str = Field(
        default="", description="omniclaude's classifier intent, e.g. research."
    )
    sensitive: bool = Field(
        default=False, description="omniclaude's sensitivity gate kept it local."
    )
    timeout_seconds: float | None = Field(
        default=None,
        gt=0,
        description="The hook's own limit; a prompt never waits longer than this.",
    )
    project_folder: object = Field(
        default=None, description="The open project, as the hook event says it."
    )

    @classmethod
    def of(
        cls,
        fields: dict[str, object],
        session_id: str,
        sensitive: bool,
        intent: str,
        timeout: object,
    ) -> ModelPromptDelegateRequest:
        """The request for a UserPromptSubmit hook payload."""
        return cls.model_validate(
            {
                "prompt": str(fields.get("prompt") or ""),
                "session_id": session_id,
                "transcript_path": str(fields.get("transcript_path") or ""),
                "intent": intent,
                "sensitive": sensitive,
                "timeout_seconds": timeout or None,
            }
        )


class ModelPromptDelegateResult(BaseModel):
    """What happened, and the hook's whole stdout for Claude Code."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    outcome: EnumPromptDelegateOutcome
    detail: str = Field(default="", description="The hook outcome when not answered.")
    model: str = ""
    run_id: str = ""
    correlation_id: str = ""
    rule: str = Field(
        default="",
        description="The routing rule that decided where the prompt went (AC52).",
    )
    excerpt: EnumPromptExcerpt | None = Field(
        default=None,
        description=(
            "No longer set: a delegated prompt is self-contained, so no recent "
            "conversation is sent with it (OMN-23413 Amendment 18)."
        ),
    )
    receipt: ModelHistoryReceipt | None = Field(
        default=None,
        description=(
            "Set when hook_output hands over waiting exchanges: acknowledge it "
            "after the output is written and flushed."
        ),
    )
    hook_output: str = Field(
        default="",
        description=(
            "The UserPromptSubmit hook's stdout: additionalContext that orders Claude "
            "to reply with the answer (never a block, which Claude Code draws as a "
            "warning, OMN-26776), additionalContext with delegated exchanges Claude "
            "has not seen, or nothing. Plain stdout would become Claude's context."
        ),
    )

    @property
    def log_line(self) -> str:
        why = f"{self.outcome}:{self.detail}" if self.detail else str(self.outcome)
        line = (
            f"prompt {why} rule={self.rule or '-'} model={self.model or '-'} "
            f"run={self.run_id or '-'}"
        )
        return f"{line} excerpt={self.excerpt}" if self.excerpt else line
