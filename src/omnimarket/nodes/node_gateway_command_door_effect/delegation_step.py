# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The delegation step a runtime's poller hands to its own delegation call (OMN-15739).

The poller makes no model call itself. A pulled step goes through ``HandlerDelegateSkill``, the handler the ``onex
delegate`` command runs, so the user's own model list, routing, quality gate and receipts apply exactly as they do for a
local delegation. A step that names a model outside the user's own list is refused before the handler is reached, with
the typed error ``ModelNotInUserListError`` (code ``MODEL_NOT_IN_USER_LIST``).
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Callable
from typing import Any, Final, Protocol
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, ValidationError

MODEL_NOT_IN_USER_LIST: Final = "MODEL_NOT_IN_USER_LIST"

#: One entry of the user's own model list: (backend id, model id).
UserModelEntry = tuple[str, str]


class ModelDelegationStep(BaseModel):
    """One delegation step as the cloud sends it. It names no endpoint and carries no key."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    prompt: str = Field(min_length=1)
    task_type: str = Field(default="reasoning", min_length=1, max_length=64)
    model: str | None = Field(default=None, min_length=1, max_length=256)
    max_tokens: int | None = Field(default=None, ge=1)
    tenant_id: str | None = None


class ModelDelegationStepAnswer(BaseModel):
    """What the delegation call returns for one completed step."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    answer: str
    model: str
    backend_id: str | None = None
    finish_reason: str
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    cost_usd: float | None = None
    latency_ms: int | None = None


class ModelNotInUserListError(Exception):
    """The step names a model that is not in this runtime user's own model list; no model was called."""

    code: Final = MODEL_NOT_IN_USER_LIST

    def __init__(self, requested_model: str, user_models: tuple[str, ...]) -> None:
        self.requested_model = requested_model
        self.user_models = user_models
        super().__init__(
            f"{MODEL_NOT_IN_USER_LIST}: {requested_model!r} is not in your model list "
            f"({', '.join(user_models) or 'no model declared'})"
        )


class DelegationStepFailedError(Exception):
    """The delegation call ended without an answer; ``reason`` is the terminal's own."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


class ProtocolDelegationStepCall(Protocol):
    """This runtime's own delegation call: one step in, one answer naming its model out."""

    def call(
        self, step: ModelDelegationStep, *, tenant_id: str, correlation_id: str | None
    ) -> ModelDelegationStepAnswer: ...


def user_model_list(task_type: str) -> tuple[UserModelEntry, ...]:
    """The runtime user's own models: those declared on this machine and those chosen in ``onex models``."""
    from omnimarket.handlers.delegation_first_choice import selected_model_routes
    from omnimarket.handlers.routing.local_byok_route import (
        registered_local_model_routes,
    )

    routes = (
        *registered_local_model_routes(task_type),
        *selected_model_routes(task_type),
    )
    return tuple(dict.fromkeys((r.backend_id, r.model_id) for r in routes))


def _failure_reason(response: Any) -> str:
    """One bounded line naming why the delegation ended without an answer; never the prompt or a key."""
    if response is None:
        return "no-terminal"
    cause = getattr(response, "terminal_failure_cause", None)
    cause_text = str(getattr(cause, "value", cause)) if cause is not None else ""
    detail = (
        getattr(response, "terminal_failure_reason", None)
        or getattr(response, "error_message", None)
        or ""
    )
    return " ".join(f"{cause_text} {detail}".split())[:240] or "no-terminal"


class HandlerDelegationStepCall:
    """Hands one step to ``HandlerDelegateSkill`` after checking its model against the user's own list."""

    def __init__(
        self,
        *,
        handler: Any | None = None,
        user_models: Callable[[str], tuple[UserModelEntry, ...]] = user_model_list,
    ) -> None:
        self._handler = handler
        self._user_models = user_models

    def _delegate_handler(self) -> Any:
        if self._handler is None:
            from omnimarket.nodes.node_delegate_skill_orchestrator.handlers.handler_delegate_skill import (
                HandlerDelegateSkill,
            )

            self._handler = HandlerDelegateSkill()
        return self._handler

    def call(
        self, step: ModelDelegationStep, *, tenant_id: str, correlation_id: str | None
    ) -> ModelDelegationStepAnswer:
        from omnimarket.models.delegation.wire.model_delegate_skill_request import (
            ModelDelegateSkillRequest,
        )

        backend_id: str | None = None
        if step.model is not None:
            listed = self._user_models(step.task_type)
            backend_id = next((b for b, m in listed if m == step.model), None)
            if backend_id is None:
                raise ModelNotInUserListError(
                    step.model, tuple(dict.fromkeys(m for _, m in listed))
                )
        fields: dict[str, Any] = {
            "prompt": step.prompt,
            "task_type": step.task_type,
            "source": "external-client",
            "tenant_id": tenant_id,
            "backend_id": backend_id,
            "max_tokens": step.max_tokens,
        }
        if correlation_id is not None:
            with contextlib.suppress(ValueError):
                fields["correlation_id"] = UUID(correlation_id)
        try:
            request = ModelDelegateSkillRequest(**fields)
        except ValidationError as exc:
            raise DelegationStepFailedError("request-invalid") from exc
        response = asyncio.run(self._delegate_handler().handle(request))
        if response is None or response.status != "completed":
            raise DelegationStepFailedError(_failure_reason(response))
        attempts = list(getattr(response, "attempts", None) or [])
        last = attempts[-1] if attempts else None
        model = response.model_name or (last.model_id if last is not None else "")
        metrics = response.metrics
        return ModelDelegationStepAnswer(
            answer=response.response,
            model=model,
            backend_id=last.backend_id if last is not None else backend_id,
            finish_reason=response.status,
            prompt_tokens=metrics.input_tokens,
            completion_tokens=metrics.output_tokens,
            cost_usd=metrics.cost_usd,
            latency_ms=metrics.latency_ms,
        )
