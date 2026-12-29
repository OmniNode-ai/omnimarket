# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A loopback gateway that replays one recorded receipt, so the whole path runs with no key and no cost."""

from __future__ import annotations

import json
import threading
import uuid
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any


class ReplayGateway:
    """A local test gateway that replays recorded workflow responses."""

    def __init__(
        self, *, api_key: str, receipt: dict[str, object], tenant_b_workflow_id: str
    ) -> None:
        """Initialize the gateway with credentials and recorded data."""
        self._api_key = api_key
        self._receipt = receipt
        self._tenant_b_workflow_id = tenant_b_workflow_id
        self.requests: list[tuple[str, str]] = []
        self._workflows: dict[str, dict[str, object]] = {}
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def base_url(self) -> str:
        """Return the base URL of the running server."""
        if self._server is None:
            raise RuntimeError("gateway is not running")
        host, port = self._server.server_address
        return f"http://{host}:{port}"

    def __enter__(self) -> ReplayGateway:
        """Start the server in a daemon thread and return self."""
        handler_class = self._make_handler()
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), handler_class)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, exc_type: object, exc_value: object, traceback: object) -> None:
        """Stop the server and join its thread."""
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        if self._thread is not None:
            self._thread.join()
            self._thread = None

    def _make_handler(self) -> type[BaseHTTPRequestHandler]:
        """Create a request handler bound to this gateway instance."""
        gateway = self

        class Handler(BaseHTTPRequestHandler):
            """Handle HTTP requests for the replay gateway."""

            def log_message(self, format: str, *args: object) -> None:
                """Silence request logging."""

            def do_GET(self) -> None:
                """Handle GET requests."""
                gateway._handle(self, "GET")

            def do_POST(self) -> None:
                """Handle POST requests."""
                gateway._handle(self, "POST")

            def do_PUT(self) -> None:
                """Handle PUT requests."""
                gateway._handle(self, "PUT")

            def do_PATCH(self) -> None:
                """Handle PATCH requests."""
                gateway._handle(self, "PATCH")

            def do_DELETE(self) -> None:
                """Handle DELETE requests."""
                gateway._handle(self, "DELETE")

        return Handler

    def _handle(self, handler: BaseHTTPRequestHandler, method: str) -> None:
        """Dispatch a request after recording it and checking authentication."""
        path = handler.path.split("?", 1)[0]
        self.requests.append((method, path))
        if handler.headers.get("x-api-key") != self._api_key:
            self._send_json(handler, 401, {"detail": "invalid api key"})
            return
        if method == "GET" and path == "/v1/workflows/contracts":
            self._send_json(handler, 200, {"contracts": []})
            return
        if method == "POST" and path == "/v1/workflows":
            self._read_body(handler)
            now = datetime.now(UTC).isoformat()
            workflow_id = str(uuid.uuid4())
            envelope_id = str(uuid.uuid4())
            correlation_id = str(uuid.uuid4())
            self._workflows[workflow_id] = {
                "workflow_id": workflow_id,
                "envelope_id": envelope_id,
                "correlation_id": correlation_id,
                "workflow_type": "delegation-inference",
                "status": "published",
                "command_topic": "replay",
                "submitted_at": now,
                "updated_at": now,
            }
            self._send_json(
                handler,
                202,
                {
                    "workflow_id": workflow_id,
                    "envelope_id": envelope_id,
                    "correlation_id": correlation_id,
                    "workflow_type": "delegation-inference",
                    "status": "published",
                },
            )
            return
        parts = path.split("/")
        if (
            method == "GET"
            and len(parts) == 5
            and parts[1] == "v1"
            and parts[2] == "workflows"
            and parts[4] in {"status", "receipt"}
        ):
            workflow_id = parts[3]
            remembered: dict[str, object] | None = self._workflows.get(workflow_id)
            if remembered is None or workflow_id == self._tenant_b_workflow_id:
                self._send_json(handler, 404, {"detail": "workflow not found"})
                return
            if parts[4] == "status":
                self._send_json(
                    handler,
                    200,
                    {
                        "workflow_id": remembered["workflow_id"],
                        "workflow_type": remembered["workflow_type"],
                        "status": "completed",
                        "envelope_id": remembered["envelope_id"],
                        "correlation_id": remembered["correlation_id"],
                        "command_topic": remembered["command_topic"],
                        "submitted_at": remembered["submitted_at"],
                        "updated_at": remembered["updated_at"],
                    },
                )
                return
            receipt: dict[str, Any] = dict(self._receipt)
            receipt["workflow_id"] = remembered["workflow_id"]
            receipt["correlation_id"] = remembered["correlation_id"]
            self._send_json(handler, 200, receipt)
            return
        self._send_json(handler, 404, {"detail": "not found"})

    @staticmethod
    def _read_body(handler: BaseHTTPRequestHandler) -> bytes:
        """Read and return the request body, if any."""
        length_header = handler.headers.get("Content-Length")
        if length_header is None:
            return b""
        try:
            length = int(length_header)
        except ValueError:
            return b""
        if length <= 0:
            return b""
        return handler.rfile.read(length)

    @staticmethod
    def _send_json(
        handler: BaseHTTPRequestHandler, status: int, payload: dict[str, object]
    ) -> None:
        """Send a JSON response with the given status."""
        body = json.dumps(payload).encode("utf-8")
        handler.send_response(status)
        handler.send_header("Content-Type", "application/json")
        handler.send_header("Content-Length", str(len(body)))
        handler.end_headers()
        handler.wfile.write(body)
