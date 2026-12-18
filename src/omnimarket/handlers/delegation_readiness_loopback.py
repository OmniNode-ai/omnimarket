# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Loopback rung ports that are proven to reach the stub (or to refuse) before a readiness leg uses them.

A bind to port 0 can return a port that answers as another service: on a host whose k3s NodePort range sits inside the
ephemeral range, a NodePort is an iptables DNAT with no listening socket, so the bind succeeds and every request is
rewritten to the ingress, which answers HTTP 404. Each stub is therefore asked for its own ``/health`` and must answer
with its per-server token header, and a stopped rung's port must refuse a connect; a port that fails is closed and
replaced, at most ``MAX_REPLACEMENTS`` times.
"""

from __future__ import annotations

import http.client
import socket
import threading
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from uuid import uuid4

STUB_TOKEN_HEADER = "X-Readiness-Stub-Token"
MAX_REPLACEMENTS = 20
_PROBE_WAIT_SECONDS = 2.0


class ForeignLoopbackPortError(RuntimeError):
    """No loopback port that reaches the stub (or refuses) was found within ``MAX_REPLACEMENTS`` tries."""

    def __init__(self, port: int, tries: int, role: str) -> None:
        super().__init__(
            f"loopback port {port} answered as another service for a {role} rung after {tries} tries"
        )
        self.port = port
        self.tries = tries
        self.role = role


def _free_port(host: str) -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind((host, 0))
        return int(probe.getsockname()[1])


def _new_server(
    host: str, handler: type[BaseHTTPRequestHandler]
) -> ThreadingHTTPServer:
    return ThreadingHTTPServer((host, 0), handler)


def _answers_with_token(host: str, port: int, token: str) -> bool:
    connection = http.client.HTTPConnection(host, port, timeout=_PROBE_WAIT_SECONDS)
    try:
        connection.request("GET", "/health")
        return connection.getresponse().getheader(STUB_TOKEN_HEADER) == token
    except (OSError, http.client.HTTPException):
        return False
    finally:
        connection.close()


def _refuses_connect(host: str, port: int) -> bool:
    try:
        socket.create_connection((host, port), timeout=_PROBE_WAIT_SECONDS).close()
    except ConnectionRefusedError:
        return True
    except OSError:
        return False
    return False


def start_verified_server(
    host: str, make_handler: Callable[[str], type[BaseHTTPRequestHandler]]
) -> tuple[ThreadingHTTPServer, threading.Thread, int]:
    """Start one server whose own ``/health`` is reached on its port; replace a port that answers as another service."""
    port = 0
    for _ in range(MAX_REPLACEMENTS):
        token = uuid4().hex
        server = _new_server(host, make_handler(token))
        server.daemon_threads = True
        port = int(server.server_address[1])
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        if _answers_with_token(host, port, token):
            return server, thread, port
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
    raise ForeignLoopbackPortError(port, MAX_REPLACEMENTS, "healthy")


def free_refusing_port(host: str) -> int:
    """A loopback port nothing accepts on: a connect to it is refused."""
    port = 0
    for _ in range(MAX_REPLACEMENTS):
        port = _free_port(host)
        if _refuses_connect(host, port):
            return port
    raise ForeignLoopbackPortError(port, MAX_REPLACEMENTS, "stopped")
