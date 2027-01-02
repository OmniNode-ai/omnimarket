# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Golden chain for node_embedding_request_effect (OMN-28882).

The typed request goes through the real handler and the real embedding effect
transport to a local stand-in server, and comes back as the typed response.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest
from omnibase_infra.nodes.node_llm_embedding_effect import ModelLlmEmbeddingRequest

from omnimarket.nodes.node_embedding_request_effect import (
    HandlerEmbeddingRequestEffect,
)

pytestmark = pytest.mark.unit

VECTOR = [0.25, 0.5, 0.75]


class _Server(ThreadingHTTPServer):
    received: list[tuple[str, dict[str, Any]]]


class _EmbeddingStandIn(BaseHTTPRequestHandler):
    server: _Server

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.received.append((self.path, body))
        reply = json.dumps(
            {
                "data": [{"index": 0, "embedding": VECTOR}],
                "model": body["model"],
                "usage": {"prompt_tokens": 1, "total_tokens": 1},
            }
        ).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(reply)))
        self.end_headers()
        self.wfile.write(reply)

    def log_message(self, format: str, *args: Any) -> None:
        return None


@pytest.fixture
def server() -> Iterator[_Server]:
    stand_in = _Server(("127.0.0.1", 0), _EmbeddingStandIn)
    stand_in.received = []
    thread = threading.Thread(target=stand_in.serve_forever, daemon=True)
    thread.start()
    try:
        yield stand_in
    finally:
        stand_in.shutdown()
        stand_in.server_close()
        thread.join()


async def test_golden_chain_request_to_vector(
    server: _Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LLM_ENDPOINT_CIDR_ALLOWLIST", "127.0.0.0/8")
    monkeypatch.setenv("LOCAL_LLM_SHARED_SECRET", "stand-in-secret")

    response = await HandlerEmbeddingRequestEffect().handle(
        ModelLlmEmbeddingRequest(
            base_url=f"http://127.0.0.1:{server.server_address[1]}",
            model="embedding",
            texts=("one text",),
            max_retries=0,
        )
    )

    assert list(response.embeddings[0].vector) == VECTOR
    assert server.received == [
        ("/v1/embeddings", {"model": "embedding", "input": ["one text"]})
    ]
