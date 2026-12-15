# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""append_criteria opens a fresh tracker for its write (OMN-27662).

The read helper closes the tracker it used. The write used to reuse that same
closed tracker, so every real write raised the closed-client error. The fake
here raises on any use after its own close(), and never touches Linear.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from omnimarket.nodes.node_create_ticket.handlers.handler_create_ticket import (
    HandlerCreateTicket,
    ModelCreateTicketRequest,
)

pytestmark = pytest.mark.unit

CLOSED_CLIENT_ERROR = "Cannot send a request, as the client has been closed"
_AC1 = "- [ ] AC1: first -- falsifier: x"
_AC2 = "- [ ] AC2: new -- falsifier: y"
_BODY = f"Gate: OMN-1\n\n## Acceptance criteria\n\n{_AC1}\n\n## Notes\n\nkeep\n"


class _ClosingTracker:
    """Fake tracker: any call after close() raises the recorded incident error."""

    def __init__(self, store: dict[str, str]) -> None:
        self._store = store
        self.closed = False

    def _guard(self) -> None:
        if self.closed:
            raise RuntimeError(CLOSED_CLIENT_ERROR)

    def _issue(self, issue_id: str) -> SimpleNamespace:
        return SimpleNamespace(
            identifier=issue_id,
            title="Synthetic",
            description=self._store["description"],
            state="Backlog",
            url="https://linear.app/x",
        )

    async def get_issue(self, issue_id: str) -> SimpleNamespace:
        self._guard()
        return self._issue(issue_id)

    async def update_issue(
        self, issue_id: str, updates: dict[str, str]
    ) -> SimpleNamespace:
        self._guard()
        self._store["description"] = updates["description"]
        return self._issue(issue_id)

    async def close(self, timeout_seconds: float = 30.0) -> None:
        del timeout_seconds
        self.closed = True


class _Handler(HandlerCreateTicket):
    """Hands out a fresh fake per _get_tracker call, as production does."""

    def __init__(self, store: dict[str, str]) -> None:
        super().__init__()
        self.store = store
        self.trackers: list[_ClosingTracker] = []

    def _get_tracker(self) -> _ClosingTracker:  # type: ignore[override]
        tracker = _ClosingTracker(self.store)
        self.trackers.append(tracker)
        return tracker

    def _assert_lane_actor(self, surface: str) -> None:
        del surface


def _request(operation: str) -> ModelCreateTicketRequest:
    fields: dict[str, object] = {"operation": operation, "ticket_id": "OMN-91003"}
    if operation == "append_criteria":
        fields.update(criterion_label="AC2", criterion_line=_AC2)
    return ModelCreateTicketRequest.model_validate(fields)


def test_append_criteria_after_read_on_one_handler(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("LINEAR_API_KEY", raising=False)
    handler = _Handler({"description": _BODY})
    assert handler.handle(_request("read")).status == "read"
    result = handler.handle(_request("append_criteria"))
    assert result.status == "criteria_appended"
    assert _AC2 in handler.store["description"].splitlines()
    # read, append's read and append's write each open their own client
    assert len(handler.trackers) == 3
    assert all(t.closed for t in handler.trackers)


def test_append_criteria_closed_client_incident(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The incident: a real write raised the closed-client error after the read."""
    monkeypatch.delenv("LINEAR_API_KEY", raising=False)
    handler = _Handler({"description": _BODY})
    try:
        result = handler.handle(_request("append_criteria"))
    except RuntimeError as exc:  # pragma: no cover - the broken-code path
        pytest.fail(f"append_criteria raised {exc!s}")
    assert result.status == "criteria_appended"
    assert CLOSED_CLIENT_ERROR not in result.description_body
