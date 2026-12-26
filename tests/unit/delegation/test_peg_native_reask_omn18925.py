# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""A model server's "unexpected tool format" HTTP 500 is named and re-asked once.

A local model that writes a tool call when the request declares no tools makes
its server answer HTTP 500 (llama.cpp: "... does not match the expected
peg-native format"). The bus effect asks the same model once more, saying that
no tools exist; the orchestrator gives the reason its own class and sends the
backend row's reasoning effort.
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from omnibase_core.models.delegation.wire import ModelInferenceIntent

from omnimarket.enums.enum_delegation_failure_class import EnumDelegationFailureClass
from omnimarket.handlers.routing import (
    delegation_backend_resolution as backend_resolution,
)
from omnimarket.nodes.node_delegation_orchestrator.handlers.handler_delegation_workflow import (
    HandlerDelegationWorkflow,
    _inference_error_failure_class,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_delegation_request import (
    ModelDelegationRequest,
)
from omnimarket.nodes.node_delegation_routing_reducer.models.model_routing_decision import (
    ModelRoutingDecision,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers import (
    handler_inference_intent as handler_mod,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers.handler_inference_intent import (
    HandlerInferenceIntent,
)

MODEL = "served-reasoner"

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("stub_provider_quota_reader")]

PEG_NATIVE_500_BODY: dict[str, Any] = {
    "error": {
        "code": 500,
        "message": "The model produced output that does not match the expected peg-native format",
        "type": "server_error",
    }
}

PLAIN_500_BODY: dict[str, Any] = {
    "error": {
        "message": "boom",
    }
}

OK_COMPLETION: dict[str, Any] = {
    "id": "chatcmpl-ok",
    "choices": [{"finish_reason": "stop", "message": {"content": "ok"}}],
    "usage": {"prompt_tokens": 10, "completion_tokens": 1, "total_tokens": 11},
}


@contextmanager
def _served(
    responses: list[Any],
) -> Iterator[tuple[str, list[dict[str, Any]]]]:
    """A real loopback model server that answers POSTs from *responses* in order.

    Each element of *responses* is either a ``dict`` (returned as a 200 body) or
    a ``(status_code, body)`` tuple.  Every decoded request body is appended to
    *captured* so tests can inspect what the handler actually sent.
    """

    captured: list[dict[str, Any]] = []

    class _ModelServer(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self._reply(200, {"data": [{"id": MODEL}]})

        def do_POST(self) -> None:
            raw = self.rfile.read(int(self.headers["Content-Length"]))
            captured.append(json.loads(raw))
            idx = len(captured) - 1
            entry = responses[idx] if idx < len(responses) else responses[-1]
            if isinstance(entry, tuple):
                status, body = entry
            else:
                status, body = 200, entry
            self._reply(status, body)

        def _reply(self, status: int, body: dict[str, Any]) -> None:
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), _ModelServer)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        url = f"http://127.0.0.1:{server.server_address[1]}/v1/chat/completions"
        yield url, captured
    finally:
        server.shutdown()
        server.server_close()


def _make_intent(url: str) -> ModelInferenceIntent:
    return ModelInferenceIntent(
        base_url=url,
        model=MODEL,
        system_prompt="s",
        prompt="p",
        max_tokens=64,
        temperature=0.3,
        timeout_seconds=30.0,
        correlation_id=uuid4(),
    )


def test_peg_native_reask_succeeds_on_retry() -> None:
    """First POST gets a peg-native 500; second POST succeeds with content 'ok'."""
    with _served([(500, PEG_NATIVE_500_BODY), OK_COMPLETION]) as (url, captured):
        intent = _make_intent(url)
        result = HandlerInferenceIntent().handle(intent)

    assert result.error_message == ""
    assert result.content == "ok"

    post_requests = [r for r in captured if "model" in r]
    assert len(post_requests) == 2
    assert all(r["model"] == MODEL for r in post_requests)

    first_system = post_requests[0].get("messages", [{}])[0].get("content", "")
    second_system = post_requests[1].get("messages", [{}])[0].get("content", "")
    assert "No tools exist" not in first_system
    assert "No tools exist" in second_system


def test_peg_native_reask_exhausted_returns_error() -> None:
    """Every POST gets the peg-native 500; handler gives up after 2 attempts."""
    with _served([(500, PEG_NATIVE_500_BODY)]) as (url, captured):
        intent = _make_intent(url)
        result = HandlerInferenceIntent().handle(intent)

    post_requests = [r for r in captured if "model" in r]
    assert len(post_requests) == 2
    assert result.error_message.startswith("unexpected_tool_format: ")


def test_peg_native_reask_plain_500_no_retry() -> None:
    """A plain 500 body does not trigger the peg-native re-ask path."""
    with _served([(500, PLAIN_500_BODY)]) as (url, captured):
        intent = _make_intent(url)
        result = HandlerInferenceIntent().handle(intent)

    post_requests = [r for r in captured if "model" in r]
    assert len(post_requests) == 1
    assert "unexpected_tool_format" not in result.error_message


def test_peg_native_reask_gets_only_the_time_left(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A first answer that used the whole call limit leaves no time to re-ask."""
    real = handler_mod._resolve_effective_timeout
    calls: list[float] = []

    def _spent_after_first(intent: ModelInferenceIntent) -> float:
        calls.append(intent.timeout_seconds)
        if len(calls) == 1:
            return real(intent)
        return float(intent.timeout_seconds) + 1.0

    monkeypatch.setattr(handler_mod, "_resolve_effective_timeout", _spent_after_first)
    with _served([(500, PEG_NATIVE_500_BODY)]) as (url, captured):
        result = HandlerInferenceIntent().handle(_make_intent(url))

    assert len(captured) == 1
    assert result.error_message.startswith("unexpected_tool_format: ")


def test_peg_native_reask_limit_is_never_longer_than_the_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[float] = []
    real = handler_mod._resolve_effective_timeout

    def _record(intent: ModelInferenceIntent) -> float:
        time.sleep(0.01)
        seen.append(float(intent.timeout_seconds))
        return real(intent)

    monkeypatch.setattr(handler_mod, "_resolve_effective_timeout", _record)
    with _served([(500, PEG_NATIVE_500_BODY), OK_COMPLETION]) as (url, _):
        HandlerInferenceIntent().handle(_make_intent(url))

    assert min(seen) < 30.0


def test_peg_native_reask_reason_is_its_own_class() -> None:
    message = "unexpected_tool_format: provider HTTP 500 Internal Server Error"
    assert (
        _inference_error_failure_class(message)
        is EnumDelegationFailureClass.UNEXPECTED_TOOL_FORMAT
    )


def _decision(correlation_id: UUID) -> ModelRoutingDecision:
    return ModelRoutingDecision(
        correlation_id=correlation_id,
        task_type="reasoning",
        selected_model=MODEL,
        selected_backend_id=uuid4(),
        selected_backend_ref="local-coder",
        endpoint_url="http://127.0.0.1:8000/v1/chat/completions",
        cost_tier="low",
        max_context_tokens=65536,
        max_tokens=4096,
        system_prompt="s",
        rationale="fixture",
        tier_name="local",
    )


@pytest.mark.parametrize("effort", ["low", None])
def test_the_bus_path_sends_the_backend_rows_reasoning_effort(
    effort: str | None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    overlay = tmp_path / "overlay.yaml"
    overlay.write_text(
        "backends:\n"
        "  - backend_id: local-coder\n"
        "    endpoint_url: http://127.0.0.1:8000/v1/chat/completions\n"
        "    model_name: served-reasoner\n"
        + (f"    reasoning_effort: {effort}\n" if effort else ""),
        encoding="utf-8",
    )
    monkeypatch.setenv("BIFROST_OVERLAY_PATH", str(overlay))
    # This directory's conftest pins the loader's default overlay to an absent
    # file; None lets the binding above decide, as in a deployed runtime.
    monkeypatch.setitem(
        backend_resolution.load_bifrost_backends.__kwdefaults__, "overlay_path", None
    )
    handler = HandlerDelegationWorkflow()
    correlation_id = uuid4()
    handler.handle_delegation_request(
        ModelDelegationRequest(
            prompt="Which train arrives first?",
            task_type="reasoning",
            correlation_id=correlation_id,
            emitted_at=datetime.now(UTC),
        )
    )
    events = handler.handle_routing_decision(_decision(correlation_id))

    (intent,) = [e for e in events if isinstance(e, ModelInferenceIntent)]
    options = intent.provider_request_options or {}
    assert options.get("reasoning_effort") == effort
