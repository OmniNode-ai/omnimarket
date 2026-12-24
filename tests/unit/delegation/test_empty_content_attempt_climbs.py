# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-21370: an empty provider reply is a typed rung failure that climbs.

Run 1da2d870-5ae8-4b65-9d09-7f881125d4c9 recorded its only attempt as
``failure_class`` unknown with error "API returned empty message content" and
terminated without asking another rung.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from uuid import NAMESPACE_DNS, UUID, uuid4, uuid5

import pytest

from omnimarket.enums.enum_delegation_failure_class import EnumDelegationFailureClass
from omnimarket.nodes.node_delegation_orchestrator.handlers.handler_delegation_workflow import (
    HandlerDelegationWorkflow,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_delegation_request import (
    ModelDelegationRequest,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_delegation_result import (
    ModelDelegationResult,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_inference_intent import (
    ModelInferenceIntent,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_inference_response_data import (
    ModelInferenceResponseData,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_routing_intent import (
    ModelRoutingIntent,
)
from omnimarket.nodes.node_delegation_routing_reducer.models.model_routing_decision import (
    ModelRoutingDecision,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers import transport
from omnimarket.nodes.node_llm_delegation_call_effect.handlers.handler_inference_intent import (
    HandlerInferenceIntent,
)

pytestmark = [
    pytest.mark.unit,
    pytest.mark.usefixtures("stub_provider_quota_reader", "_routable_higher_tier"),
]

_MODEL = "stub-model"
_EMPTY_MESSAGE_ERROR = "API returned empty message content"


@pytest.fixture
def _routable_higher_tier(frontier_unconfigured_bifrost: None) -> None:
    """A routing config where a tier above the first rung is routable."""


@pytest.fixture(autouse=True)
def _fresh_served_models_state() -> Iterator[None]:
    transport.served_models_cache.clear()
    yield
    transport.served_models_cache.clear()


class _StubProvider:
    """A loopback provider whose chat reply carries the given message content."""

    def __init__(self, content: str) -> None:
        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:
                return

            def _send(self, status: int, body: dict[str, Any]) -> None:
                raw = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:
                self._send(404, {"error": "not found"})

            def do_POST(self) -> None:
                self.rfile.read(int(self.headers.get("Content-Length", "0")))
                self._send(
                    200,
                    {
                        "id": "chatcmpl-stub",
                        "model": _MODEL,
                        "choices": [
                            {
                                "message": {"content": content},
                                "finish_reason": "stop",
                            }
                        ],
                        "usage": {
                            "prompt_tokens": 3,
                            "completion_tokens": 0,
                            "total_tokens": 3,
                        },
                    },
                )

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    @property
    def chat_url(self) -> str:
        host, port = self._server.server_address[:2]
        return f"http://{host!s}:{port}/v1/chat/completions"

    def __enter__(self) -> _StubProvider:
        self._thread.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self._server.shutdown()
        self._server.server_close()


def _call_stub(correlation_id: UUID, content: str) -> ModelInferenceResponseData:
    with _StubProvider(content) as provider:
        return HandlerInferenceIntent().handle(
            ModelInferenceIntent(
                base_url=provider.chat_url,
                model=_MODEL,
                system_prompt="You are a test author.",
                prompt="Write a test.",
                max_tokens=256,
                temperature=0.0,
                timeout_seconds=10.0,
                correlation_id=correlation_id,
            )
        )


def _decision(correlation_id: UUID, tier_name: str) -> ModelRoutingDecision:
    return ModelRoutingDecision(
        correlation_id=correlation_id,
        task_type="test",
        selected_model=_MODEL,
        selected_backend_id=uuid5(NAMESPACE_DNS, f"backends/{tier_name}"),
        endpoint_url="http://127.0.0.1:1/v1/chat/completions",
        cost_tier="low",
        max_context_tokens=65536,
        max_tokens=4096,
        system_prompt="You are a test author.",
        rationale=f"routed via tier '{tier_name}'",
        tier_name=tier_name,
    )


def _started_workflow(tier_name: str) -> tuple[HandlerDelegationWorkflow, UUID]:
    handler = HandlerDelegationWorkflow(workflows={})
    cid = uuid4()
    handler.handle_delegation_request(
        ModelDelegationRequest(
            prompt="Write unit tests for verify_registration.py",
            task_type="test",
            correlation_id=cid,
            emitted_at=datetime.now(UTC),
        )
    )
    handler.handle_routing_decision(_decision(cid, tier_name))
    return handler, cid


def test_failure_class_of_an_empty_reply_is_typed_and_keeps_the_error_text() -> None:
    handler, cid = _started_workflow("local")
    response = _call_stub(cid, "")
    assert response.error_message == _EMPTY_MESSAGE_ERROR

    handler.handle_inference_response(response)

    attempt = handler.workflows[cid].escalation_history[0]
    assert attempt.failure_class == EnumDelegationFailureClass.INVALID_JSON.value
    assert attempt.failure_reasons == (_EMPTY_MESSAGE_ERROR,)


def test_climbs_from_an_empty_reply_to_the_next_rung() -> None:
    handler, cid = _started_workflow("local")

    events = handler.handle_inference_response(_call_stub(cid, ""))

    routing = [event for event in events if isinstance(event, ModelRoutingIntent)]
    assert len(routing) == 1
    assert not any(isinstance(event, ModelDelegationResult) for event in events)

    next_tier = routing[0].min_tier_name
    assert next_tier is not None
    handler.handle_routing_decision(_decision(cid, next_tier))
    handler.handle_inference_response(_call_stub(cid, "### ANSWER\ndef test_x(): pass"))

    workflow = handler.workflows[cid]
    assert workflow.escalation_count == 1
    assert workflow.inference_content == "def test_x(): pass"


def test_receipt_1da2d870_empty_cloud_reply_is_typed_and_not_terminal() -> None:
    handler, cid = _started_workflow("cheap_cloud")

    events = handler.handle_inference_response(
        ModelInferenceResponseData(
            correlation_id=cid,
            content="",
            model_used=_MODEL,
            latency_ms=50,
            error_message=_EMPTY_MESSAGE_ERROR,
        )
    )

    assert not any(isinstance(event, ModelDelegationResult) for event in events)
    assert any(isinstance(event, ModelRoutingIntent) for event in events)
    attempt = handler.workflows[cid].escalation_history[0]
    assert attempt.failure_class == EnumDelegationFailureClass.INVALID_JSON.value
    assert attempt.failure_reasons == (_EMPTY_MESSAGE_ERROR,)
