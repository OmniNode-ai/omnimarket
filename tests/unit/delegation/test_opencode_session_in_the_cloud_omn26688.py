# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26688 AC15: a cloud task to OpenCode says who asks and which conversation it is.

OpenCode's Go page (opencode.ai/docs/console/go, read 2026-12-30) asks a client to name
itself in the user agent and to send one stable id for each conversation in
``x-opencode-session``. One task is one conversation.

What can go wrong, written down before the code:

1. A cloud task to OpenCode or OpenCode Go goes out without one of the two headers.
2. The id changes when the task is tried again: without tools, with the next model, with
   the same model, or after the run was saved and loaded.
3. Two tasks of one customer share an id.
4. Another provider, or an address that only looks like OpenCode's, gets the headers.
5. The id holds the customer or the key, or is not the one the user's computer builds.
6. The key or a header of the route is lost.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from importlib import metadata
from typing import Any
from unittest.mock import patch
from uuid import NAMESPACE_DNS, UUID, uuid4, uuid5

import pytest
from omnibase_core.models.delegation.wire import ModelInferenceIntent

from omnimarket.handlers.routing.byok_provider_backends import (
    resolve_byok_provider_backend,
)
from omnimarket.nodes.node_delegation_orchestrator.handlers.handler_delegation_workflow import (
    HandlerDelegationWorkflow,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_delegation_request import (
    ModelDelegationRequest,
)
from omnimarket.nodes.node_delegation_orchestrator.state_codec import decode, encode
from omnimarket.nodes.node_delegation_routing_reducer.models.model_routing_decision import (
    ModelRoutingDecision,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers import (
    handler_inference_intent as call_step,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers.handler_llm_delegation_call import (
    HandlerLlmDelegationCall,
)
from omnimarket.nodes.node_llm_delegation_call_effect.models.model_llm_delegation_call_request import (
    ModelLlmDelegationCallRequest,
)
from tests.unit.delegation.provider_stand_in import (
    KEY,
    TASK,
    TENANT,
    StandIn,
    chat_answer,
    every_provider_is_here,
    from_the_cloud,
    row_url,
)

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("stub_provider_quota_reader")]

SESSION = "x-opencode-session"
AGENT = f"onex/{metadata.version('omnimarket')}"
OPENCODE = ["opencode", "opencode-go"]
MODELS = ("model-a", "model-b", "model-c")

Said = tuple[int, dict[str, Any]]
NOT_OFFERED: Said = (404, {"error": {"message": "no", "code": "model_not_found"}})
BUSY: Said = (503, {"error": {"message": "busy"}})
WROTE_A_TOOL_CALL: Said = (
    500,
    {"error": {"message": "does not match the expected peg-native format"}},
)


@pytest.fixture
def stand_in(monkeypatch: pytest.MonkeyPatch) -> Iterator[StandIn]:
    with every_provider_is_here(monkeypatch) as here:
        yield here


def _run_a_task(stand_in: StandIn, provider: str, says: list[Said]) -> UUID:
    """One cloud task on three models. ``says`` has the answer to each call in turn.

    The run is saved and loaded between two calls, as the runtime does it.
    """
    row = resolve_byok_provider_backend(provider)
    assert row is not None
    workflow, task = HandlerDelegationWorkflow(), uuid4()
    workflow.handle_delegation_request(
        ModelDelegationRequest(
            prompt=TASK,
            task_type="document",
            correlation_id=task,
            emitted_at=datetime.now(UTC),
            tenant_id=TENANT,
        )
    )
    events: list[Any] = list(
        workflow.handle_routing_decision(
            ModelRoutingDecision(
                correlation_id=task,
                task_type="document",
                selected_model=MODELS[0],
                model_candidates=MODELS,
                selected_backend_id=uuid5(
                    NAMESPACE_DNS, f"omninode.ai/backends/{row.backend_id}"
                ),
                selected_backend_ref=row.backend_id,
                endpoint_url=row.endpoint_url,
                route=row.backend_id,
                provider=provider,
                api_key_ref="cred_test_omn26688",
                cost_tier="tenant_byok",
                tier_name="tenant_overlay",
                max_context_tokens=128000,
                timeout_ms=300000,
                max_tokens=4096,
                system_prompt="s",
                rationale="test",
            )
        )
    )
    for said in says:
        (call,) = [e for e in events if isinstance(e, ModelInferenceIntent)]
        stand_in.says = said
        with patch.object(call_step, "_resolve_api_key", return_value=KEY):
            answer = call_step.HandlerInferenceIntent().handle(call)
        workflow.workflows[task] = decode(encode(workflow.workflows[task]))
        events = list(workflow.handle_inference_response(answer))
    return task


@pytest.mark.parametrize("provider", OPENCODE)
def test_a_cloud_task_names_onex_and_its_conversation(
    provider: str, stand_in: StandIn
) -> None:
    answer = from_the_cloud(provider, MODELS[0])

    assert not answer.error_message
    assert stand_in.urls == [row_url(provider)]
    (headers,) = stand_in.headers
    assert headers["user-agent"] == AGENT
    assert headers.get(SESSION) == f"ses_{answer.correlation_id.hex}"
    assert headers["authorization"] == f"Bearer {KEY}"


@pytest.mark.parametrize("provider", OPENCODE)
def test_every_try_of_one_task_has_the_same_id(
    provider: str, stand_in: StandIn
) -> None:
    task = _run_a_task(
        stand_in,
        provider,
        [NOT_OFFERED, BUSY, WROTE_A_TOOL_CALL, (200, chat_answer(MODELS[1]))],
    )

    asked = [body["model"] for body in stand_in.bodies]
    # The third model wrote a tool call, so the call step asked it twice.
    assert asked == [*MODELS, MODELS[2], MODELS[1]]
    assert [sent.get(SESSION) for sent in stand_in.headers] == [
        f"ses_{task.hex}"
    ] * len(asked)
    assert {sent["user-agent"] for sent in stand_in.headers} == {AGENT}


def test_two_tasks_of_one_customer_have_two_ids(stand_in: StandIn) -> None:
    for _ in range(2):
        _run_a_task(stand_in, "opencode-go", [(200, chat_answer(MODELS[0]))])

    first, second = (sent.get(SESSION) for sent in stand_in.headers)
    assert first
    assert second
    assert first != second


def test_the_id_is_the_one_that_the_users_computer_sends(stand_in: StandIn) -> None:
    answer = from_the_cloud("opencode-go", MODELS[0])
    task = str(answer.correlation_id)
    computer, _ = HandlerLlmDelegationCall._resolve_outbound_headers(
        ModelLlmDelegationCallRequest(
            request_id=task,
            correlation_id=task,
            causation_id=task,
            model_id=MODELS[0],
            endpoint_ref=row_url("opencode-go"),
            prompt=TASK,
            prompt_hash="0" * 64,
            timeout_seconds=5,
        )
    )

    (cloud,) = stand_in.headers
    assert cloud.get(SESSION) == computer[SESSION]
    assert cloud["user-agent"] == computer["User-Agent"]


def test_a_header_of_the_route_is_kept(stand_in: StandIn) -> None:
    from_the_cloud("opencode", MODELS[0], extra_headers={"x-of-the-route": "kept"})

    (headers,) = stand_in.headers
    assert headers["x-of-the-route"] == "kept"
    assert SESSION in headers


@pytest.mark.parametrize(
    ("provider", "url"),
    [
        ("openai", None),
        ("openrouter", None),
        ("gemini", None),
        ("glm", None),
        ("reflection", None),
        ("anthropic", None),
        ("local", "http://127.0.0.1:9/v1/chat/completions"),
        ("openai_compatible", "https://opencode.ai.example.com/v1/chat/completions"),
        ("openai_compatible", "https://notopencode.ai/v1/chat/completions"),
        ("openai_compatible", "https://example.com/opencode.ai/chat/completions"),
    ],
)
def test_no_other_address_gets_the_headers(
    provider: str, url: str | None, stand_in: StandIn
) -> None:
    from_the_cloud(provider, MODELS[0], url=url)

    (headers,) = stand_in.headers
    assert SESSION not in headers
    assert "onex" not in headers["user-agent"]
