# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One task from the cloud or from the user's computer, with a server on this machine
in place of every provider (OMN-26688).

The cloud half runs the real workflow and the real call step, the other half the real
local dispatch. No other address can be reached. With ``PROVIDER_REQUESTS_FILE`` set,
every request is also written there, one JSON per line.
"""

from __future__ import annotations

import json
import os
import socket
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest.mock import patch
from uuid import NAMESPACE_DNS, uuid4, uuid5

import httpx
import pytest
from omnibase_core.models.delegation.wire import (
    ModelInferenceIntent,
    ModelInferenceResponseData,
)

from omnimarket.handlers import openai_compatible_endpoint
from omnimarket.handlers.routing.byok_provider_backends import (
    resolve_byok_provider_backend,
)
from omnimarket.inference import local_byok_credential_adapter as credentials
from omnimarket.nodes.node_delegation_orchestrator.handlers.handler_delegation_workflow import (
    HandlerDelegationWorkflow,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_delegation_request import (
    ModelDelegationRequest,
)
from omnimarket.nodes.node_delegation_routing_reducer.models.model_routing_decision import (
    ModelRoutingDecision,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers import (
    handler_inference_intent as call_step,
)
from tests.chains.local.harness import (
    install_rungs,
    run_local_delegation,
    use_local_store,
)

KEY = "acme.customer.41f7c2d9e0"
TENANT = "a0ea038d-8538-494c-b004-4ceaf9677fac"
TASK = "Write two sentences about the sea."
CUSTOM = "https://models.example.com/v1/chat/completions"
SAID = "### ANSWER\nThe sea is wide. It is also deep."


def chat_answer(model: str, **choice: Any) -> dict[str, Any]:
    """A chat-completions answer; ``choice`` changes its one choice."""
    return {
        "model": model,
        "choices": [{"message": {"content": SAID}, "finish_reason": "stop"} | choice],
        "usage": {"prompt_tokens": 9, "completion_tokens": 5, "total_tokens": 14},
    }


def claude_answer(model: str, **changes: Any) -> dict[str, Any]:
    """An answer of Anthropic's Messages API."""
    return {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": model,
        "content": [{"type": "text", "text": SAID}],
        "stop_reason": "end_turn",
        "usage": {"input_tokens": 9, "output_tokens": 7},
    } | changes


class StandIn:
    """The server, what it was sent, and what it says when a test sets ``says``."""

    def __init__(self) -> None:
        self.urls: list[str] = []
        self.headers: list[dict[str, str]] = []
        self.bodies: list[dict[str, Any]] = []
        self.says: tuple[int, dict[str, Any]] | None = None
        outer = self

        class _Answers(BaseHTTPRequestHandler):
            def log_message(self, *_args: object) -> None:
                return

            def do_GET(self) -> None:
                self._say(404, {})

            def do_POST(self) -> None:
                size = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(size))
                url = self.headers["X-Meant-For"]
                outer._keep(url, dict(self.headers.items()), body)
                answer = claude_answer if url.endswith("/messages") else chat_answer
                self._say(*(outer.says or (200, answer(body["model"]))))

            def _say(self, status: int, body: dict[str, Any]) -> None:
                text = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(text)))
                self.end_headers()
                self.wfile.write(text)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _Answers)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def _keep(self, url: str, headers: dict[str, str], body: dict[str, Any]) -> None:
        self.urls.append(url)
        self.headers.append({name.lower(): value for name, value in headers.items()})
        self.bodies.append(body)
        if path := os.environ.get("PROVIDER_REQUESTS_FILE"):
            case = os.environ.get("PYTEST_CURRENT_TEST", "")
            with open(path, "a", encoding="utf-8") as file:
                file.write(json.dumps({"test": case, "url": url, "body": body}) + "\n")


@contextmanager
def every_provider_is_here(monkeypatch: pytest.MonkeyPatch) -> Iterator[StandIn]:
    """Every request goes to the stand-in, and nothing leaves this machine."""
    here = StandIn()
    send = httpx.HTTPTransport.handle_request
    connect = socket.socket.connect
    look_up = socket.getaddrinfo

    def to_the_stand_in(
        self: httpx.HTTPTransport, request: httpx.Request
    ) -> httpx.Response:
        request.headers["X-Meant-For"] = str(request.url).split("?")[0]
        request.url = httpx.URL(f"http://127.0.0.1:{here.server.server_port}/")
        return send(self, request)

    def every_name_is_public(host: Any, port: Any, *args: Any, **kwargs: Any) -> Any:
        # OMN-28737: the cloud looks a customer's own server up before it calls it.
        # No name is asked for outside this machine.
        name = host.decode() if isinstance(host, bytes) else str(host or "")
        if name in ("", "localhost") or ":" in name or name.replace(".", "").isdigit():
            return look_up(host, port, *args, **kwargs)
        found = ("93.184.216.34", port or 0)
        return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", found)]

    def only_this_machine(self: socket.socket, address: Any) -> None:
        if isinstance(address, tuple) and address[0] not in ("127.0.0.1", "::1"):
            raise AssertionError(f"the test tried to reach {address[0]}")
        connect(self, address)

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", to_the_stand_in)
    monkeypatch.setattr(socket.socket, "connect", only_this_machine)
    monkeypatch.setattr(socket, "getaddrinfo", every_name_is_public)
    monkeypatch.delenv("DELEGATION_RUNTIME_PROFILE", raising=False)
    try:
        yield here
    finally:
        here.server.shutdown()
        here.server.server_close()


def row_url(provider: str) -> str:
    row = resolve_byok_provider_backend(provider)
    assert row is not None
    return row.endpoint_url


def from_the_cloud(
    provider: str,
    model: str,
    *,
    url: str | None = None,
    task: str = TASK,
    task_type: str = "document",
    extra_headers: dict[str, str] | None = None,
    **changes: Any,
) -> ModelInferenceResponseData:
    """What the call step gives back for one cloud task. ``local`` and ``vllm`` have no key.

    ``changes`` are fields of the request that reaches the call step.
    """
    keyless = provider in ("local", "vllm")
    row = None if keyless else resolve_byok_provider_backend(provider)
    backend = "local-coder" if row is None else row.backend_id
    workflow = HandlerDelegationWorkflow()
    correlation_id = uuid4()
    workflow.handle_delegation_request(
        ModelDelegationRequest(
            prompt=task,
            task_type=task_type,
            correlation_id=correlation_id,
            emitted_at=datetime.now(UTC),
            tenant_id=TENANT,
        )
    )
    events = workflow.handle_routing_decision(
        ModelRoutingDecision(
            correlation_id=correlation_id,
            task_type=task_type,
            selected_model=model,
            selected_backend_id=uuid5(NAMESPACE_DNS, f"omninode.ai/backends/{backend}"),
            selected_backend_ref=backend,
            endpoint_url=url or row_url(provider),
            route=backend,
            provider=provider,
            api_key_ref=None if keyless else "cred_test_omn26688",
            extra_headers=extra_headers,
            cost_tier="local" if keyless else "tenant_byok",
            tier_name="local" if keyless else "tenant_overlay",
            max_context_tokens=128000,
            timeout_ms=300000,
            max_tokens=4096,
            system_prompt="s",
            rationale="test",
        )
    )
    (intent,) = [e for e in events if isinstance(e, ModelInferenceIntent)]
    intent = intent.model_copy(update=changes)
    key = None if keyless else KEY
    with patch.object(call_step, "_resolve_api_key", return_value=key):
        return call_step.HandlerInferenceIntent().handle(intent)


async def from_this_computer(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    provider: str,
    model: str,
    *,
    url: str | None = None,
    task: str = TASK,
    task_type: str = "document",
    backend_id: str = "chosen-rung",
) -> Any:
    """What the local dispatch gives back for the same task."""
    url = url or row_url(provider)
    db_path = use_local_store(monkeypatch, tmp_path)
    keyless = provider in ("local", "vllm")
    install_rungs(
        monkeypatch,
        [
            {
                "backend_id": backend_id,
                "provider": provider,
                "endpoint_url": url,
                "model_name": model,
                "secret_ref": None if keyless else f"llm.{provider}.api_key",
                "tier": "local" if keyless else "cheap_frontier",
                "timeout_ms": 300000,
                "max_tokens": 4096,
                "capabilities": [task_type],
            }
        ],
    )
    if not keyless:
        custom = url.removesuffix("/v1/chat/completions") if url == CUSTOM else None
        with openai_compatible_endpoint.registering_endpoint(provider, custom):
            saved = credentials.register_local_byok_credential(
                provider,
                KEY,
                models=(model,),
                model_chosen_by="customer",
                db_path=db_path,
            )
        if custom:  # as HandlerLocalSecretStore does after it
            openai_compatible_endpoint.record_base_url(saved, custom, db_path=db_path)
    return await run_local_delegation(
        prompt=task,
        db_path=db_path,
        correlation_id=uuid4(),
        task_type=task_type,
        backend_id=backend_id,
    )
