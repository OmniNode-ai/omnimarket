# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Empty provider content retains its error and can move to another rung."""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import urlsplit
from uuid import NAMESPACE_DNS, UUID, uuid4, uuid5

import pytest

from omnimarket.enums.enum_delegation_failure_class import EnumDelegationFailureClass
from omnimarket.nodes.node_delegation_orchestrator.handlers.handler_delegation_workflow import (
    HandlerDelegationWorkflow,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_delegation_request import (
    ModelDelegationRequest,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_inference_intent import (
    ModelInferenceIntent,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_inference_response_data import (
    ModelInferenceResponseData,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_quality_gate_intent import (
    ModelQualityGateIntent,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_routing_intent import (
    ModelRoutingIntent,
)
from omnimarket.nodes.node_delegation_routing_reducer.models.model_routing_decision import (
    ModelRoutingDecision,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers.handler_inference_intent import (
    HandlerInferenceIntent,
)

pytestmark = [
    pytest.mark.unit,
    pytest.mark.usefixtures(
        "stub_provider_quota_reader", "frontier_unconfigured_bifrost"
    ),
]

_ERROR = "API returned empty message content"
_MODEL = "empty-content-stub"
_RECEIPT = {
    "run_id": "1da2d870-5ae8-4b65-9d09-7f881125d4c9",
    "correlation_id": "e4c695c2-3c54-436b-9e3a-7d45861d6384",
    "model": "cohere/north-mini-code:free",
    "tier": "cheap_frontier",
    "error_message": _ERROR,
    "failure_class": "unknown",
    "attempts_count": 1,
    "escalation_count": 0,
    "terminal_failure_reason": "provider_error",
}


@pytest.fixture
def provider() -> Iterator[tuple[str, list[str]]]:
    calls: list[str] = []

    class Provider(BaseHTTPRequestHandler):
        def log_message(self, *args: object) -> None:
            pass

        def _respond(self, body: dict[str, object]) -> None:
            payload = json.dumps(body).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def do_GET(self) -> None:
            self._respond({"data": [{"id": _MODEL}]})

        def do_POST(self) -> None:
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            calls.append(urlsplit(self.path).path)
            self._respond(
                {
                    "model": _MODEL,
                    "choices": [
                        {
                            "message": {
                                "content": ""
                                if "empty" in self.path
                                else "### ANSWER\nA summary."
                            },
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {
                        "prompt_tokens": 17,
                        "completion_tokens": 2,
                        "total_tokens": 19,
                    },
                }
            )

    server = HTTPServer(("127.0.0.1", 0), Provider)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", calls
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _route(
    cid: UUID, endpoint: str, tier: str, model: str = _MODEL
) -> ModelRoutingDecision:
    return ModelRoutingDecision(
        correlation_id=cid,
        task_type="summarization",
        selected_model=model,
        selected_backend_id=uuid5(NAMESPACE_DNS, f"empty-content/{tier}"),
        endpoint_url=endpoint,
        cost_tier="low",
        max_context_tokens=131072,
        max_tokens=512,
        system_prompt="Return a summary.",
        rationale="Stub rung for empty-content recovery.",
        tier_name=tier,
    )


def _start(
    endpoint: str, *, cid: UUID | None = None, model: str = _MODEL
) -> tuple[HandlerDelegationWorkflow, ModelInferenceIntent]:
    cid = cid or uuid4()
    handler = HandlerDelegationWorkflow(workflows={})
    handler.handle_delegation_request(
        ModelDelegationRequest(
            correlation_id=cid,
            prompt="Summarize this short text.",
            task_type="summarization",
            emitted_at=datetime.now(UTC),
        )
    )
    events = handler.handle_routing_decision(
        _route(cid, endpoint, "cheap_frontier", model)
    )
    return handler, next(
        event for event in events if isinstance(event, ModelInferenceIntent)
    )


def test_empty_content_failure_class_keeps_provider_error(
    provider: tuple[str, list[str]],
) -> None:
    endpoint, calls = provider
    handler, intent = _start(f"{endpoint}/empty/v1/chat/completions")
    response = HandlerInferenceIntent().handle(intent)
    assert response.error_message == _ERROR
    assert response.total_tokens == 19
    handler.handle_inference_response(response)
    attempt = handler.workflows[intent.correlation_id].escalation_history[0]
    assert attempt.failure_reasons == (_ERROR,)
    assert attempt.failure_class == EnumDelegationFailureClass.INVALID_JSON.value
    assert calls == ["/empty/v1/chat/completions"]


def test_empty_content_climbs_to_an_answering_rung(
    provider: tuple[str, list[str]],
) -> None:
    endpoint, calls = provider
    handler, intent = _start(f"{endpoint}/empty/v1/chat/completions")
    events = handler.handle_inference_response(HandlerInferenceIntent().handle(intent))
    routing = next(event for event in events if isinstance(event, ModelRoutingIntent))
    assert routing.min_tier_name == "cheap_cloud"
    assert handler.workflows[intent.correlation_id].escalation_count == 1
    next_events = handler.handle_routing_decision(
        _route(
            intent.correlation_id,
            f"{endpoint}/answer/v1/chat/completions",
            routing.min_tier_name,
        )
    )
    next_intent = next(
        event for event in next_events if isinstance(event, ModelInferenceIntent)
    )
    response = HandlerInferenceIntent().handle(next_intent)
    assert response.error_message == ""
    assert response.content
    assert any(
        isinstance(event, ModelQualityGateIntent)
        for event in handler.handle_inference_response(response)
    )
    assert calls == ["/empty/v1/chat/completions", "/answer/v1/chat/completions"]


def test_receipt_1da2d870_empty_content_has_a_typed_attempt() -> None:
    """Replay the recorded inference failure through the deployed workflow seam."""
    cid = UUID(_RECEIPT["correlation_id"])
    handler, _ = _start(
        "https://provider.test/v1/chat/completions", cid=cid, model=_RECEIPT["model"]
    )
    events = handler.handle_inference_response(
        ModelInferenceResponseData(
            correlation_id=cid,
            content="",
            model_used=_RECEIPT["model"],
            error_message=_RECEIPT["error_message"],
        )
    )
    attempt = handler.workflows[cid].escalation_history[0]
    assert attempt.failure_reasons == (_RECEIPT["error_message"],)
    assert attempt.failure_class == EnumDelegationFailureClass.INVALID_JSON.value
    assert any(isinstance(event, ModelRoutingIntent) for event in events)
