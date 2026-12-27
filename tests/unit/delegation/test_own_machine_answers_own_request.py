# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28107, the machine's side: the runtime on a user's machine answers from that machine's own endpoint.

The endpoint is a real loopback HTTP server. The handler is the one the contract names.
"""

from __future__ import annotations

import inspect
import json
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from uuid import uuid4

import pytest
from omnibase_core.container import ModelONEXContainer
from omnibase_core.models.delegation.wire import (
    EnumCredentialSource,
    ModelInferenceIntent,
)
from pydantic import ValidationError

from omnimarket.nodes.node_llm_delegation_call_effect.handlers import (
    handler_inference_intent,
    transport,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers.handler_inference_intent import (
    HandlerTenantInferenceIntent,
)
from omnimarket.nodes.node_llm_delegation_call_effect.own_machine_settings import (
    ModelOwnMachineSettings,
    load_own_machine_settings,
)

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("stub_provider_quota_reader")]

MODEL = "tenant-own-model"
CONTRACT = Path(inspect.getfile(ModelOwnMachineSettings)).with_name("contract.yaml")


class _Endpoint(BaseHTTPRequestHandler):
    seen: list[dict[str, str]]

    def do_POST(self) -> None:
        self.rfile.read(int(self.headers.get("Content-Length", "0")))
        self.seen.append(dict(self.headers.items()))
        body = json.dumps(
            {
                "id": "chatcmpl-own",
                "model": MODEL,
                "choices": [{"message": {"content": "Paris"}, "finish_reason": "stop"}],
                "usage": {
                    "prompt_tokens": 12,
                    "completion_tokens": 4,
                    "total_tokens": 16,
                },
            }
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        return None


@contextmanager
def _serving(port: int = 0) -> Iterator[tuple[str, list[dict[str, str]]]]:
    seen: list[dict[str, str]] = []
    server = HTTPServer(
        ("127.0.0.1", port), type("_Bound", (_Endpoint,), {"seen": seen})
    )
    threading.Thread(target=server.serve_forever, daemon=True).start()
    # The served-model cache is process-wide and keyed by URL, and the system
    # reuses ports: an earlier server's listing must not answer for this one.
    transport.served_models_cache.clear()
    try:
        yield f"http://127.0.0.1:{server.server_port}/v1/chat/completions", seen
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture
def endpoint() -> Iterator[tuple[str, list[dict[str, str]]]]:
    with _serving() as served:
        yield served


def _intent(machine: str) -> ModelInferenceIntent:
    return ModelInferenceIntent(
        base_url=f"own-machine://{machine}",
        model=MODEL,
        system_prompt="s",
        prompt="p",
        max_tokens=16,
        correlation_id=uuid4(),
        inference_attempt_id=uuid4(),
        route="own-machine",
        provider=machine,
        tenant_id="a",
        task_type="research",
        expected_credential_source=EnumCredentialSource.NONE,
    )


def _handler() -> HandlerTenantInferenceIntent:
    return HandlerTenantInferenceIntent(ModelONEXContainer())


async def test_own_machine_answers_from_its_own_endpoint(
    monkeypatch: pytest.MonkeyPatch, endpoint: tuple[str, list[dict[str, str]]]
) -> None:
    url, seen = endpoint
    monkeypatch.setattr(
        handler_inference_intent,
        "load_own_machine_settings",
        lambda _contract: ModelOwnMachineSettings(
            own_machine_runtime_id="edge-1", own_machine_endpoint_url=url
        ),
    )
    intent = _intent("edge-1")
    response = await _handler().handle_async(intent)
    assert response.error_message == ""
    assert (response.content, response.model_used) == ("Paris", MODEL)
    assert (response.prompt_tokens, response.completion_tokens) == (12, 4)
    # What the cloud matches the answer by.
    assert (response.route, response.provider) == ("own-machine", "edge-1")
    assert response.inference_attempt_id == intent.inference_attempt_id
    [headers] = seen
    assert "Authorization" not in headers


async def test_own_machine_ignores_a_stale_listing_on_a_reused_port(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with _serving() as (url, _):
        pass
    transport.served_models_cache[url] = (time.monotonic(), frozenset({"other-model"}))
    port = int(url.split(":")[2].split("/")[0])
    with _serving(port) as (url, _):
        monkeypatch.setattr(
            handler_inference_intent,
            "load_own_machine_settings",
            lambda _contract: ModelOwnMachineSettings(
                own_machine_runtime_id="edge-1", own_machine_endpoint_url=url
            ),
        )
        response = await _handler().handle_async(_intent("edge-1"))
    assert (response.error_message, response.content) == ("", "Paris")


async def test_own_machine_does_not_answer_for_another_machine(
    monkeypatch: pytest.MonkeyPatch, endpoint: tuple[str, list[dict[str, str]]]
) -> None:
    url, seen = endpoint
    monkeypatch.setattr(
        handler_inference_intent,
        "load_own_machine_settings",
        lambda _contract: ModelOwnMachineSettings(
            own_machine_runtime_id="edge-1", own_machine_endpoint_url=url
        ),
    )
    response = await _handler().handle_async(_intent("edge-2"))
    assert response.error_message == "own-machine-failed"
    assert seen == []


def test_own_machine_is_nobody_by_default() -> None:
    settings = load_own_machine_settings(CONTRACT, {})
    assert (settings.own_machine_runtime_id, settings.own_machine_endpoint_url) == (
        "",
        "",
    )


def test_own_machine_name_and_endpoint_are_set_together() -> None:
    with pytest.raises(ValidationError):
        ModelOwnMachineSettings(
            own_machine_runtime_id="edge-1", own_machine_endpoint_url=""
        )
