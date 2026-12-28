# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Linear at the wire for the ticket node: every request either transport sends is counted.

The node reaches Linear through httpx (the infra adapter) and urllib (the GraphQL gateway);
both are replaced at their lowest send, so the handler is wired as production wires it.
"""

from __future__ import annotations

import email.message
import io
import json
import threading
import urllib.error
import urllib.request
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from omnimarket.handlers.overlay_store import customer_path_settings
from omnimarket.nodes.node_create_ticket import HandlerCreateTicket

NOW = datetime(2026, 12, 24, 20, 0, 0, tzinfo=UTC)


class Clock:
    def __init__(self) -> None:
        self.now = NOW

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


def issue(ticket_id: str) -> dict[str, object]:
    return {
        "id": f"uuid-{ticket_id}",
        "identifier": ticket_id,
        "title": f"title of {ticket_id}",
        "description": "body",
        "state": {"name": "Backlog", "type": "backlog"},
        "assignee": {"id": "user-1", "name": "Someone"},
        "url": f"https://linear.invalid/{ticket_id}",
        "parent": {"identifier": "OMN-1"},
        "project": {"id": "proj-1", "name": "Goal"},
        "children": {
            "pageInfo": {"hasNextPage": False},
            "nodes": [{"identifier": "OMN-9", "state": {"type": "started"}}],
        },
        "attachments": {
            "pageInfo": {"hasNextPage": False},
            "nodes": [{"url": "https://example.invalid/pr/1"}],
        },
        "history": {
            "pageInfo": {"hasNextPage": False, "endCursor": None},
            "nodes": [
                {
                    "createdAt": "2026-12-01T00:00:00Z",
                    "actor": {"id": "user-1"},
                    "fromState": {"name": "Triage", "type": "triage"},
                    "toState": {"name": "Backlog", "type": "backlog"},
                }
            ],
        },
    }


class Linear:
    """Answers every query; ``limited`` makes it answer the recorded 429."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.requests: list[dict[str, object]] = []
        self.limited: dict[str, str] | None = None
        self.history_pages = 1
        self.gate: threading.Event | None = None
        self.arrived = threading.Event()
        self._lock = threading.Lock()

        async def _send(
            transport: httpx.AsyncHTTPTransport, request: httpx.Request
        ) -> httpx.Response:
            status, headers, body = self.answer(json.loads(request.content))
            return httpx.Response(status, headers=headers, json=body, request=request)

        def _urlopen(request: urllib.request.Request, timeout: float = 0) -> io.BytesIO:
            assert isinstance(request.data, bytes)
            status, headers, body = self.answer(json.loads(request.data))
            if status >= 400:
                message = email.message.Message()
                for name, value in headers.items():
                    message[name] = value
                raise urllib.error.HTTPError(
                    request.full_url, status, "refused", message, None
                )
            return io.BytesIO(json.dumps(body).encode())

        monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", _send)
        monkeypatch.setattr(urllib.request, "urlopen", _urlopen)

    @property
    def count(self) -> int:
        return len(self.requests)

    def answer(
        self, payload: dict[str, object]
    ) -> tuple[int, dict[str, str], dict[str, object]]:
        with self._lock:
            self.requests.append(payload)
        self.arrived.set()
        if self.gate is not None:
            assert self.gate.wait(10)
        if self.limited is not None:
            body = {"errors": [{"extensions": {"code": "RATELIMITED"}}]}
            return 429, self.limited, body
        query = str(payload["query"])
        variables = payload.get("variables") or {}
        assert isinstance(variables, dict)
        if "commentCreate" in query:
            comment = {"id": "c-1", "body": "b", "createdAt": "2026-12-24T20:00:00Z"}
            return (
                200,
                {},
                {"data": {"commentCreate": {"success": True, "comment": comment}}},
            )
        ticket_id = str(variables.get("id") or variables.get("identifier") or "OMN-2")
        found = issue(ticket_id)
        history = found["history"]
        assert isinstance(history, dict)
        after = variables.get("after")
        page = 1 if after is None else int(str(after)) + 1
        if page < self.history_pages:
            history["pageInfo"] = {"hasNextPage": True, "endCursor": str(page)}
        return 200, {}, {"data": {"viewer": {"id": "writer-1"}, "issue": found}}


class Handler(HandlerCreateTicket):
    def _linear_api_key(self) -> str:
        return "test-credential"


class Store:
    def __init__(self, document: dict[str, object] | None) -> None:
        self.document = document

    async def read_current(self, overlay_id: str) -> dict[str, object] | None:
        if overlay_id != "node_create_ticket" or self.document is None:
            return None
        return {"document": self.document, "revision": 1}


def use_store(
    monkeypatch: pytest.MonkeyPatch, document: dict[str, object] | None
) -> None:
    store = Store(document)
    monkeypatch.setattr(
        customer_path_settings, "declared_store_from_inputs", lambda *_: store
    )
