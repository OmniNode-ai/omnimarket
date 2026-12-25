# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A local model added by URL in setup is the one its test calls (OMN-26867).

The failure: setup wrote the model to ``<state dir>/bifrost_overrides.yaml``
while the test's resolver read the ``BIFROST_OVERLAY_PATH`` binding, so setup
reported the model added and its test said "No delegation backend local-url
with a populated endpoint_url". Setup and test must name one file; where the
resolver would read none, setup refuses and names the path.

The server is a stub OpenAI-compatible HTTP server on loopback; the test
delegation resolves its backend through the routing authority's own loader, as
``onex delegate`` does, then calls the endpoint it found.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from omnimarket.handlers.routing import delegation_backend_resolution as resolution
from omnimarket.nodes.node_model_setup_effect.handlers import handler_model_setup
from omnimarket.nodes.node_model_setup_effect.handlers.handler_model_setup import (
    HandlerModelSetup,
    ModelSetupRefusedError,
)
from omnimarket.nodes.node_model_setup_effect.models.model_model_setup_request import (
    ModelModelSetupRequest,
)
from omnimarket.nodes.node_model_setup_effect.models.model_model_setup_result import (
    ModelModelSetupResult,
)

pytestmark = pytest.mark.unit

_MODEL = "stub-served-model"


class _Stub(BaseHTTPRequestHandler):
    def log_message(self, *_a: object) -> None:  # keep test output quiet
        pass

    def _send(self, body: dict[str, object]) -> None:
        raw = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:
        self._send({"object": "list", "data": [{"id": _MODEL}]})


@pytest.fixture
def stub_server() -> Iterator[str]:
    server = HTTPServer(("127.0.0.1", 0), _Stub)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}/v1"
    server.shutdown()
    server.server_close()


def _delegate_like_onex(
    tmp_path: Path, called: list[str]
) -> Callable[..., tuple[int, str, str]]:
    """Resolve the pinned backend as ``onex delegate`` does, then call it."""

    def run(backend_id: str, model: str | None = None) -> tuple[int, str, str]:
        backends = resolution.load_bifrost_backends()
        found = next(
            (
                b
                for b in backends
                if b.get("backend_id") == backend_id and b.get("endpoint_url")
            ),
            None,
        )
        if found is None:
            return (
                1,
                "",
                f"onex delegate failed: No delegation backend {backend_id!r} with "
                "a populated endpoint_url found in the bifrost config.",
            )
        called.append(str(found["endpoint_url"]))
        served = str(found["model_name"])
        receipt = tmp_path / "receipt.json"
        receipt.write_text(
            json.dumps(
                {
                    "status": "success",
                    "backend_id": backend_id,
                    "model": served,
                    "endpoint": found["endpoint_url"],
                }
            )
        )
        return 0, "", f"receipt: {receipt}\n"

    return run


@pytest.fixture
def home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    state = tmp_path / "home" / ".omninode" / "delegation"
    state.mkdir(parents=True)
    db = state / "delegation.sqlite"
    monkeypatch.setattr(handler_model_setup, "default_evidence_db_path", lambda: db)
    monkeypatch.setattr(
        "omnimarket.inference.local_byok_credential_adapter.default_evidence_db_path",
        lambda: db,
    )
    monkeypatch.setattr(resolution, "_OVERLAY_PATH", state / "bifrost_overrides.yaml")
    return state


def _add(handler: HandlerModelSetup, url: str) -> ModelModelSetupResult:
    return handler.handle(
        ModelModelSetupRequest(operation="add_local", url=url, models=(_MODEL,))
    )


def test_model_added_by_url_is_written_where_the_bound_overlay_is_read(
    stub_server: str,
    home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bound = tmp_path / "dev" / "backend.yaml"
    bound.parent.mkdir()
    bound.write_text("backends: []\n", encoding="utf-8")
    monkeypatch.setenv("BIFROST_OVERLAY_PATH", str(bound))

    called: list[str] = []
    handler = HandlerModelSetup(run_delegation=_delegate_like_onex(tmp_path, called))
    result = _add(handler, stub_server)

    assert [t.status for t in result.tests] == ["passed"], result.tests
    assert called == [f"{stub_server}/chat/completions"]
    assert "local-url" in bound.read_text(encoding="utf-8")
    assert not (home / "bifrost_overrides.yaml").exists()


def test_model_added_by_url_with_no_binding_uses_the_install_overlay(
    stub_server: str,
    home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("BIFROST_OVERLAY_PATH", raising=False)
    monkeypatch.delenv("BIFROST_CONTRACT_PATH", raising=False)
    called: list[str] = []
    handler = HandlerModelSetup(run_delegation=_delegate_like_onex(tmp_path, called))
    result = _add(handler, stub_server)
    assert [t.status for t in result.tests] == ["passed"], result.tests
    assert (home / "bifrost_overrides.yaml").is_file()


def test_refuses_with_the_path_when_the_resolver_would_read_no_overlay(
    stub_server: str,
    home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    contract = tmp_path / "bifrost_delegation.yaml"
    contract.write_text("backends: []\n", encoding="utf-8")
    monkeypatch.setenv("BIFROST_CONTRACT_PATH", str(contract))
    monkeypatch.delenv("BIFROST_OVERLAY_PATH", raising=False)
    called: list[str] = []
    handler = HandlerModelSetup(run_delegation=_delegate_like_onex(tmp_path, called))
    with pytest.raises(ModelSetupRefusedError, match="BIFROST_OVERLAY_PATH"):
        _add(handler, stub_server)
    assert not (home / "bifrost_overrides.yaml").exists()
