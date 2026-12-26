# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A model server of this computer that needs a moment is still offered (OMN-26620 AC190).

Failure mode, listed before the code (it goes on with the list of
test_find_local_servers_omn26620_a30.py):

L12 a server that needs a moment to answer, on a busy computer, reads as not there
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest

from tests.unit.cli.test_find_local_servers_omn26620_a30 import _find, _listing, ports

pytestmark = pytest.mark.unit

__all__ = ["ports", "pytestmark"]


@pytest.fixture
def slow_ollama(ports: Callable[..., None]) -> Iterator[None]:
    """A server in Ollama's place that answers after two seconds."""

    class Answer(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            time.sleep(2)
            body = _listing("library", "m-1")
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_: Any) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Answer)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    ports(ollama=int(server.server_address[1]))
    yield
    server.shutdown()
    server.server_close()


def test_ac190_a_server_that_needs_a_moment_is_offered(slow_ollama: None) -> None:
    """L12."""
    assert any(_find() for _ in range(3))  # this computer may be busy too
