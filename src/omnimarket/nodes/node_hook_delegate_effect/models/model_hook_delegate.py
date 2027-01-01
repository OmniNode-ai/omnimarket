# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The request, the result and the CLI run of the hook delegate effect."""

from __future__ import annotations

import json
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.handlers.prompt_rules import DECLINE_TOKEN as DECLINE_TOKEN

#: What a subagent task's model is told (OMN-23413). Claude's subagent could read
#: and search the user's files, run commands and use tools; the delegated model
#: cannot, so such a task is declined and the real subagent runs instead.
SUBAGENT_RULES = f"""You do a task that a coding assistant would otherwise give to one of its subagents. That subagent could read and search the user's files, run commands and use tools; you cannot.
- If the task needs any of that (reading, searching or editing the user's files or repository, running commands or tests, browsing the web, or checking live system state), or you are not confident your result is correct, reply with exactly one line: {DECLINE_TOKEN}: followed by a reason of at most five words, such as "needs the user's files". That line is your whole reply: no explanation before or after it, no apology.
- Otherwise do the task from the text you were given and reply with the result only.
- No preamble. Never claim to have read, run, edited or checked anything."""


class EnumHookDelegateOutcome(StrEnum):
    """Only ANSWERED blocks the subagent; every other outcome passes it through."""

    ANSWERED = "answered"
    NO_ONEX = "no_onex"
    TIMED_OUT = "timed_out"
    FAILED = "failed"
    NO_ANSWER = "no_answer"
    #: The model replied with the request's decline token (OMN-23413 AC33).
    DECLINED = "declined"
    #: The subagent hook's switch is off (~/.onex/delegation.json).
    PAUSED = "paused"


class EnumDelegateCliState(StrEnum):
    """How one `onex delegate` process ended."""

    EXITED = "exited"
    TIMED_OUT = "timed_out"
    NOT_STARTED = "not_started"
    NOT_FOUND = "not_found"


class ModelHookDelegateRequest(BaseModel):
    """One subagent task, the intent the hook's classifier gave it, and its time limit."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    @staticmethod
    def strings(value: object) -> list[str]:
        """Decoded strings, including nested keys and values, for sensitivity checks."""
        items = [*value.keys(), *value.values()] if isinstance(value, dict) else value
        if isinstance(items, list):
            return [
                text
                for item in items
                for text in ModelHookDelegateRequest.strings(item)
            ]
        return [value] if isinstance(value, str) else []

    task: str = Field(min_length=1, description="The subagent's prompt.")
    intent: str = Field(
        default="", description="The classifier's intent, e.g. research."
    )
    timeout_seconds: float = Field(
        gt=0, description="How long `onex delegate` may take."
    )
    session_id: str = ""
    decline_token: str = Field(
        default="",
        description=(
            "When set, a reply that declares this token ('token:' anywhere, or the "
            "token alone on a line) is DECLINED, even when onex delegate's quality "
            "gates vetoed it (OMN-23413 AC33)."
        ),
    )
    # OMN-23413 AC33: a prompt states its own definition of done. Graded by the
    # research rubric, short declines were vetoed and retried down the ladder and
    # one-sentence answers ran to thousands of tokens. Empty means the task
    # class's own default, as before.
    system_prompt: str = Field(default="", description="onex delegate --system-prompt.")
    criteria: tuple[str, ...] = Field(
        default=(), description="onex delegate --criteria slugs, in order."
    )
    criteria_mode: str = Field(
        default="", description="onex delegate --criteria-mode, with criteria."
    )
    max_tokens: int | None = Field(
        default=None, ge=1, description="onex delegate --max-tokens."
    )

    @classmethod
    def of(
        cls, tool_input: object, tool_text: str, intent: object, timeout: object
    ) -> ModelHookDelegateRequest:
        """The Agent or Task call's prompt, else its whole input as text."""
        prompt = tool_input.get("prompt") if isinstance(tool_input, dict) else None
        task = prompt if isinstance(prompt, str) and prompt.strip() else tool_text
        return cls.model_validate(
            {
                "task": task,
                "intent": str(intent or ""),
                "timeout_seconds": timeout,
                "decline_token": DECLINE_TOKEN,
                "system_prompt": SUBAGENT_RULES,
            }
        )


class ModelDelegateCliRun(BaseModel):
    """What one `onex delegate` process did."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    state: EnumDelegateCliState
    exit_code: int | None = None
    stdout: str = ""
    #: The onex CLI's refusal text; read for onex's own lines only (OMN-27629).
    stderr: str = ""
    #: What a command that its time limit stopped had written by then, as it came:
    #: bytes, also when the command was started for text.
    stopped_stderr: bytes | None = None


class ModelHookDelegateResult(BaseModel):
    """The model's answer when one came back; otherwise why the task passes through."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    outcome: EnumHookDelegateOutcome
    answer: str = Field(default="", description="The delegated answer.")
    model: str = Field(default="", description="The model that answered.")
    run_id: str = Field(default="", description="The onex delegate run id.")
    correlation_id: str = Field(
        default="",
        description="The distinct projection/trace correlation UUID, when recorded.",
    )

    @property
    def answered(self) -> bool:
        return self.outcome is EnumHookDelegateOutcome.ANSWERED

    @property
    def hook_output(self) -> str:
        """Return one-line JSON deny reason for answered results, else empty string.

        Claude Code shows a PreToolUse deny reason as the tool result, while exit 2
        showed the hook command and telemetry as an error and Claude relaunched the
        subagent.
        """
        if self.outcome is not EnumHookDelegateOutcome.ANSWERED:
            return ""
        reason = (
            f"Subagent task completed by onex delegation with {self.model} "
            f"(run {self.run_id}), in place of a Claude subagent. "
            f"This is the subagent's result: relay it as the answer and do not "
            f"launch the subagent again.\n\nResult:\n{self.answer.rstrip()}"
        )
        payload = {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": reason,
            }
        }
        return json.dumps(payload)
