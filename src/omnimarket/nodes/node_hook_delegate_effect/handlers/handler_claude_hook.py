# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The customer plugin's UserPromptSubmit hook as a node handler (OMN-26620 AC98).

It does what omniclaude's shell hook, history hook and runner did together:
with the switch off, hand Claude the delegated exchanges it has not seen; with
it on, screen the prompt, classify it and pass it to the prompt handler.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from functools import partial
from typing import TYPE_CHECKING

from omnimarket.handlers.prompt_screening.sensitivity_gate import SensitivityGate
from omnimarket.handlers.prompt_screening.task_intent_classifier import TaskClassifier
from omnimarket.nodes.node_hook_delegate_effect.handlers.handler_hook_delegate import (
    HandlerHookDelegate,
)
from omnimarket.nodes.node_hook_delegate_effect.handlers.handler_prompt_delegate import (
    HandlerPromptDelegate,
    resolve_session_id,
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


class HandlerClaudeHook:
    """Answers one hook event; the caller turns any error into silence."""

    def __init__(self, container: ModelONEXContainer) -> None:
        self._container = container

    def respond(
        self, request: ModelClaudeHookRequest, log: Callable[[str], None]
    ) -> Callable[[], None]:
        """Decide one event and log it; the returned call writes the output and
        only then consumes what it handed over."""
        result = self.handle(request)
        for line in result.log_lines:
            log(line)
        return partial(self.deliver, result, log)

    @staticmethod
    def deliver(result: ModelClaudeHookResult, log: Callable[[str], None]) -> None:
        for line in HandlerPromptDelegate.deliver(result.stdout, result.receipt):
            log(line)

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
        session_id = resolve_session_id(fields, request.session_id_fallback)
        # Even a disabled prompt starts a new turn, so switching delegation on
        # again never reuses an older turn's answers.
        HandlerHookDelegate(self._container).begin_turn(session_id)
        if not request.switch_on:
            history, receipt = HandlerPromptDelegate.drain_history(session_id)
            return ModelClaudeHookResult(
                stdout=history, receipt=receipt, log_lines=("pass off",)
            )
        if request.muted:
            return ModelClaudeHookResult(log_lines=("pass muted",))
        prompt = str(fields.get("prompt") or "")
        try:
            sensitive = bool(prompt) and SensitivityGate().check(prompt).is_sensitive
        except Exception as error:
            # Fail closed and quiet: nothing is classified or sent, and the
            # unseen history stays for a later prompt.
            return ModelClaudeHookResult(
                log_lines=(f"pass gate_error:{type(error).__name__}",)
            )
        intent = TaskClassifier().is_delegatable(prompt).classified_intent
        result = HandlerPromptDelegate(self._container).handle(
            ModelPromptDelegateRequest.of(
                fields, session_id, sensitive, intent, request.timeout_seconds
            ).model_copy(update={"project_folder": fields.get("cwd")})
        )
        return ModelClaudeHookResult(
            stdout=result.hook_output,
            receipt=result.receipt,
            log_lines=(result.log_line,),
        )
