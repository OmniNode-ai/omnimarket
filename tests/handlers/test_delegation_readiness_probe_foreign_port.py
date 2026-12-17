# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A loopback rung port that answers as another service is replaced before the leg runs (a NodePort DNAT answering 404)."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

import pytest

from omnimarket.handlers import delegation_readiness_loopback as loopback
from omnimarket.handlers.delegation_readiness_probe import (
    LoopbackStubServers,
    ModelLegSpec,
    ModelRungScript,
)

pytestmark = pytest.mark.unit


class _Foreign(BaseHTTPRequestHandler):
    """The other service: HTTP 404 and no stub token header."""

    def log_message(self, format: str, *args: object) -> None:
        return None

    def do_GET(self) -> None:
        body = b"404 page not found\n"
        self.send_response(404)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture
def foreign() -> Iterator[ThreadingHTTPServer]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Foreign)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server
    server.shutdown()
    server.server_close()
    thread.join(timeout=5)


def _leg(*behaviours: str) -> ModelLegSpec:
    return ModelLegSpec(
        name="foreign_port",
        prompt="p",
        answer="a",
        rungs=tuple(
            ModelRungScript(
                backend_id=f"r-{index}",
                model_id="m",
                behaviour=behaviour,  # type: ignore[arg-type]
            )
            for index, behaviour in enumerate(behaviours)
        ),
    )


def _ports(urls: dict[str, str]) -> dict[str, int]:
    return {key: int(urlparse(url).port or 0) for key, url in urls.items()}


def test_endpoints_replaces_foreign_port_for_healthy_rung(
    foreign: ThreadingHTTPServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = loopback._new_server
    handed: list[int] = []

    def first_port_is_foreign(host: str, handler: type[BaseHTTPRequestHandler]):  # type: ignore[no-untyped-def]
        if not handed:
            handed.append(int(foreign.server_address[1]))
            return foreign_as_stub(foreign)
        server = real(host, handler)
        handed.append(int(server.server_address[1]))
        return server

    monkeypatch.setattr(loopback, "_new_server", first_port_is_foreign)
    transport = LoopbackStubServers()
    try:
        ports = _ports(transport.endpoints(_leg("answer")))
    finally:
        transport.close()
    assert ports["r-0"] != handed[0]
    assert ports["r-0"] == handed[-1]


def foreign_as_stub(foreign: ThreadingHTTPServer) -> ThreadingHTTPServer:
    """A server object on the foreign port whose serve loop is already running elsewhere; closing it is a no-op."""

    class Alias(ThreadingHTTPServer):
        def __init__(self) -> None:
            self.server_address = foreign.server_address  # type: ignore[assignment]

        def serve_forever(self, poll_interval: float = 0.5) -> None:
            return None

        def shutdown(self) -> None:
            return None

        def server_close(self) -> None:
            return None

    return Alias()


def test_endpoints_replaces_foreign_port_for_stopped_rung(
    foreign: ThreadingHTTPServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = loopback._free_port
    handed: list[int] = []

    def first_port_is_foreign(host: str) -> int:
        port = int(foreign.server_address[1]) if not handed else real(host)
        handed.append(port)
        return port

    monkeypatch.setattr(loopback, "_free_port", first_port_is_foreign)
    transport = LoopbackStubServers()
    try:
        ports = _ports(transport.endpoints(_leg("stopped")))
    finally:
        transport.close()
    assert ports["r-0"] != handed[0]
    assert ports["r-0"] == handed[-1]


def test_endpoints_raises_typed_error_naming_the_port_after_twenty_tries(
    foreign: ThreadingHTTPServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    tries: list[int] = []

    def always_foreign(host: str) -> int:
        tries.append(1)
        return int(foreign.server_address[1])

    monkeypatch.setattr(loopback, "_free_port", always_foreign)
    transport = LoopbackStubServers()
    try:
        with pytest.raises(loopback.ForeignLoopbackPortError) as caught:
            transport.endpoints(_leg("stopped"))
    finally:
        transport.close()
    assert len(tries) == loopback.MAX_REPLACEMENTS == 20
    assert caught.value.port == int(foreign.server_address[1])
    assert str(foreign.server_address[1]) in str(caught.value)
