# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The customer plugin's UserPromptSubmit hook as a node handler (OMN-26620 AC98).

It does what omniclaude's shell hook, history hook and runner did together:
with the switch off, hand Claude the delegated exchanges it has not seen; with
it on, screen the prompt, classify it and pass it to the prompt handler.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from omnimarket.handlers.prompt_screening.sensitivity_gate import SensitivityGate
from omnimarket.handlers.prompt_screening.task_intent_classifier import TaskClassifier
from omnimarket.nodes.node_hook_delegate_effect.handlers.handler_hook_delegate import (
    HandlerHookDelegate,
)
from omnimarket.nodes.node_hook_delegate_effect.handlers.handler_prompt_delegate import (
    HandlerPromptDelegate,
)
from omnimarket.nodes.node_hook_delegate_effect.models.model_claude_hook import (
    ModelClaudeHookRequest,
    ModelClaudeHookResult,
)
from omnimarket.nodes.node_hook_delegate_effect.models.model_prompt_delegate import (
    ModelPromptDelegateRequest,
)

if TYPE_CHECKING:
    from omnibase_core.container import ModelONEXContainer

#: How long the whole hook may run beyond the delegation's own limit.
GRACE_SECONDS = 30.0


class HandlerClaudeHook:
    """Answers one hook event; the caller turns any error into silence."""

    def __init__(self, container: ModelONEXContainer) -> None:
        self._container = container

    def handle(self, request: ModelClaudeHookRequest) -> ModelClaudeHookResult:
        try:
            fields = json.loads(request.payload)
        except ValueError:
            fields = None
        if (
            not isinstance(fields, dict)
            or fields.get("hook_event_name") != "UserPromptSubmit"
        ):
            return ModelClaudeHookResult(log_lines=("pass not_a_prompt",))
        session_id = str(fields.get("session_id") or request.session_id_fallback)
        # Even a disabled prompt starts a new turn, so switching delegation on
        # again never reuses an older turn's answers.
        HandlerHookDelegate(self._container).begin_turn(session_id)
        if not request.switch_on:
            history = (
                HandlerPromptDelegate.drain_history(session_id) if session_id else ""
            )
            return ModelClaudeHookResult(stdout=history, log_lines=("pass off",))
        if request.muted:
            return ModelClaudeHookResult(log_lines=("pass muted",))
        prompt = str(fields.get("prompt") or "")
        notes: list[str] = []
        sensitive = self._sensitive(prompt, notes)
        intent = TaskClassifier().is_delegatable(prompt).classified_intent
        result = HandlerPromptDelegate(self._container).handle(
            ModelPromptDelegateRequest.of(
                fields, session_id, sensitive, intent, request.timeout_seconds
            )
        )
        return ModelClaudeHookResult(
            stdout=result.hook_output, log_lines=(*notes, result.log_line)
        )

    @staticmethod
    def _sensitive(prompt: str, notes: list[str]) -> bool:
        """Whether the prompt must stay with Claude; a broken gate says yes."""
        if not prompt:
            return False
        try:
            return SensitivityGate().check(prompt).is_sensitive
        except Exception as error:  # fail closed: nothing is sent
            notes.append(f"gate_error:{type(error).__name__}")
            return True
