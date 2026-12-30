# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Rows, events and the one real call of node_placer_row_reducer, shared by the repair tests."""

from __future__ import annotations

from typing import Any

from omnimarket.nodes.node_placer_row_reducer.handlers.handler_placer_row_reducer import (
    HandlerPlacerRowReducer,
)
from omnimarket.nodes.node_placer_row_reducer.models.model_placer_row import (
    ModelPlacerRowRequest,
)

FACTS: dict[str, Any] = {
    "repository": "example/repo",
    "commit": "a" * 40,
    "brief_digest": "brief-1",
    "ticket": "OMN-1",
    "arm": "rsd",
    "criteria": ["AC1", "AC2"],
    "host": "host-a",
}


def at(minute: int) -> str:
    return f"2030-01-01T00:{minute:02d}:00Z"


def text(number: int) -> dict[str, Any]:
    return {"number": number, "digest": f"text-{number}"}


def row(**change: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "line_key": "line-7",
        "phase": "leased",
        "holder": "placer-one",
        "lease_number": 3,
        "accepted": text(1),
        "pending": None,
        "send_number": 0,
        "attempt": 1,
        "attempts_allowed": 2,
        "assignment": None,
        "consumed": False,
        "start_seen": None,
        "hold": None,
    }
    return base | change


def assignment(**change: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "grant_id": "grant-5",
        "lease_number": 3,
        "attempt": 1,
        "revision": 1,
        "text_digest": "text-1",
        "send_number": 1,
        "assignment_digest": "digest-5",
    }
    return base | change


def marked(**change: Any) -> dict[str, Any]:
    return row(send_number=1, assignment=assignment()) | change


def granted(**change: Any) -> dict[str, Any]:
    return marked(consumed=True) | change


def run(**change: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "line_key": "line-7",
        "grant_id": "grant-5",
        "send_number": 1,
        "attempt": 1,
        "revision": 1,
        "lease_number": 3,
        "text_digest": "text-1",
        "assignment_digest": "digest-5",
    }
    return base | change


def event(kind: str, **fields: Any) -> dict[str, Any]:
    return {"kind": kind, "at": at(9)} | fields


def decide(line: dict[str, Any], change: dict[str, Any]) -> dict[str, Any]:
    """One call of the node's real ``handle``."""
    request = ModelPlacerRowRequest.model_validate(
        {"row": line, "row_version": "version-a", "event": change}
    )
    return HandlerPlacerRowReducer().handle(request).model_dump(mode="json")
