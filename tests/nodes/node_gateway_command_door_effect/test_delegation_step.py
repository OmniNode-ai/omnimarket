# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The delegation step: the poller's hand-off to the runtime's own delegation call (the onex delegate path).

The delegation handler is a double that records the typed request it is given; no model is ever called here.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from omnimarket.models.delegation.wire.model_delegate_skill_request import (
    ModelDelegateSkillRequest,
)
from omnimarket.nodes.node_gateway_command_door_effect.delegation_step import (
    MODEL_NOT_IN_USER_LIST,
    DelegationStepFailedError,
    HandlerDelegationStepCall,
    ModelDelegationStep,
    ModelNotInUserListError,
)
from omnimarket.nodes.node_gateway_command_door_effect.runtime_poller import (
    RuntimePoller,
)
from tests.nodes.node_gateway_command_door_effect.test_runtime_poller import (
    FakeTransport,
    command,
)

CORR = "7b1f4c5e-3a52-4b0e-9a55-2f1d6c0e8a11"


class FakeDelegateHandler:
    """Stands in for HandlerDelegateSkill: records the request, answers like a completed terminal."""

    def __init__(self, status: str = "completed") -> None:
        self.requests: list[ModelDelegateSkillRequest] = []
        self.status = status

    async def handle(self, request: ModelDelegateSkillRequest) -> Any:
        self.requests.append(request)
        return SimpleNamespace(
            status=self.status,
            response="pong" if self.status == "completed" else "",
            model_name="Qwen4-35B-A3B",
            terminal_failure_reason=None if self.status == "completed" else "no-route",
            terminal_failure_cause=None,
            correlation_id=request.correlation_id,
            attempts=[
                SimpleNamespace(backend_id="local-coder", model_id="Qwen4-35B-A3B")
            ],
            metrics=SimpleNamespace(
                input_tokens=4, output_tokens=2, cost_usd=0.0, latency_ms=31
            ),
        )


def own_models(task_type: str) -> tuple[tuple[str, str], ...]:
    """The runtime user's own model list: (backend id, model id) pairs."""
    return (("local-coder", "Qwen4-35B-A3B"),)


def call_handler(fake: FakeDelegateHandler) -> HandlerDelegationStepCall:
    return HandlerDelegationStepCall(handler=fake, user_models=own_models)


def test_a_step_reaches_the_delegation_handler_with_the_users_pin_and_tenant() -> None:
    fake = FakeDelegateHandler()
    step = ModelDelegationStep(
        prompt="ping", task_type="reasoning", model="Qwen4-35B-A3B", max_tokens=64
    )
    answer = call_handler(fake).call(step, tenant_id="T1", correlation_id=CORR)
    (request,) = fake.requests
    assert isinstance(request, ModelDelegateSkillRequest)
    assert (request.prompt, request.task_type) == ("ping", "reasoning")
    assert request.tenant_id == "T1"
    assert request.backend_id == "local-coder"
    assert request.max_tokens == 64
    assert request.correlation_id == UUID(CORR)
    assert answer.answer == "pong"
    assert answer.model == "Qwen4-35B-A3B"
    assert answer.backend_id == "local-coder"
    assert (answer.prompt_tokens, answer.completion_tokens) == (4, 2)


def test_a_step_naming_no_model_takes_the_users_own_routing() -> None:
    fake = FakeDelegateHandler()
    call_handler(fake).call(
        ModelDelegationStep(prompt="ping", task_type="reasoning"),
        tenant_id="T1",
        correlation_id=None,
    )
    assert fake.requests[0].backend_id is None


def test_a_model_not_in_the_user_list_is_refused_with_the_typed_error() -> None:
    fake = FakeDelegateHandler()
    step = ModelDelegationStep(prompt="x", task_type="reasoning", model="gpt-5")
    with pytest.raises(ModelNotInUserListError) as raised:
        call_handler(fake).call(step, tenant_id="T1", correlation_id=CORR)
    assert raised.value.code == MODEL_NOT_IN_USER_LIST
    assert raised.value.requested_model == "gpt-5"
    assert raised.value.user_models == ("Qwen4-35B-A3B",)
    assert fake.requests == []


def test_a_failed_terminal_is_a_typed_failure_not_an_answer() -> None:
    fake = FakeDelegateHandler(status="failed")
    with pytest.raises(DelegationStepFailedError, match="no-route"):
        call_handler(fake).call(
            ModelDelegationStep(prompt="x", task_type="reasoning"),
            tenant_id="T1",
            correlation_id=None,
        )


def test_not_in_user_list_over_the_poller_is_refused_and_posted_with_the_code() -> None:
    fake = FakeDelegateHandler()
    t = FakeTransport(
        command(payload={"prompt": "x", "task_type": "reasoning", "model": "gpt-5"})
    )
    poller = RuntimePoller(
        transport=t,
        delegation=call_handler(fake),
        runtime_id="rt-1",
        tenant_id="T1",
        wait_s=0,
    )
    out = poller.poll_once()
    assert (out.state, out.reason) == ("refused", MODEL_NOT_IN_USER_LIST)
    post = t.posts[0]
    assert post["status"] == "refused"
    assert post["error"] == MODEL_NOT_IN_USER_LIST
    assert post["receipt"]["requested_model"] == "gpt-5"
    assert fake.requests == []


def test_a_listed_model_over_the_poller_is_answered_with_the_model_named() -> None:
    fake = FakeDelegateHandler()
    t = FakeTransport(
        command(
            payload={
                "prompt": "ping",
                "task_type": "reasoning",
                "model": "Qwen4-35B-A3B",
            }
        )
    )
    poller = RuntimePoller(
        transport=t,
        delegation=call_handler(fake),
        runtime_id="rt-1",
        tenant_id="T1",
        wait_s=0,
    )
    assert poller.poll_once().state == "answered"
    post = t.posts[0]
    assert post["status"] == "ok"
    assert post["answer"] == "pong"
    assert post["receipt"]["answering_model"] == "Qwen4-35B-A3B"
    assert post["receipt"]["backend_id"] == "local-coder"
    assert len(fake.requests) == 1


def test_a_failed_delegation_is_posted_as_an_error() -> None:
    t = FakeTransport(command())
    poller = RuntimePoller(
        transport=t,
        delegation=call_handler(FakeDelegateHandler(status="failed")),
        runtime_id="rt-1",
        tenant_id="T1",
        wait_s=0,
    )
    out = poller.poll_once()
    assert (out.state, out.reason) == ("error", "delegation-failed")
    assert t.posts[0]["status"] == "error"
    assert t.posts[0]["error"] == "delegation-failed: no-route"
