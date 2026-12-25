# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Compact typed results and the assignee refusal for the ticket node.

Every operation answers with the ticket id, the operation, ok or the refusal, the
SHA-256 of the description before and after, and the lines it added. Only a read
returns the description text. A write other than a comment to a ticket assigned to
anyone but the requesting principal is refused before any Linear write.
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import NoReturn

import pytest

from omnimarket.models.model_ticket_io import ModelTicketStateTransition
from omnimarket.nodes.node_create_ticket.handlers.handler_create_ticket import (
    HandlerCreateTicket,
    ModelCreateTicketRequest,
)

pytestmark = pytest.mark.unit

_AC1 = "- [ ] AC1: first criterion -- falsifier: x"
_AC2 = "- [ ] AC2: new criterion -- falsifier: y"
_BODY = (
    f"Gate: OMN-1\n\n## Acceptance criteria\n\n{_AC1}\n\n## Notes\n\nsecret body text\n"
)


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class _Tracker:
    def __init__(self, assignee: str = "", description: str = _BODY) -> None:
        self.assignee = assignee
        self.description = description
        self.updates: list[dict[str, str]] = []
        self.comments: list[str] = []
        self.closed = False
        self.history: list[ModelTicketStateTransition] = []

    def read_state_history(self, ticket_id: str) -> list[ModelTicketStateTransition]:
        return list(self.history)

    def _issue(self, issue_id: str) -> SimpleNamespace:
        return SimpleNamespace(
            identifier=issue_id,
            title="T",
            description=self.description,
            state="Done" if self.history else "Backlog",
            assignee=self.assignee,
            url="https://linear.app/x",
        )

    async def get_issue(self, issue_id: str) -> SimpleNamespace:
        return self._issue(issue_id)

    async def update_issue(
        self, issue_id: str, updates: dict[str, str]
    ) -> SimpleNamespace:
        self.updates.append(updates)
        if "stateId" in updates:
            self.history.append(
                ModelTicketStateTransition(
                    from_state="Backlog",
                    from_type="backlog",
                    to_state="Done",
                    to_type="completed",
                    at=datetime(2026, 12, 24, tzinfo=UTC),
                )
            )
        if "description" in updates:
            self.description = updates["description"]
        return SimpleNamespace(**{**self._issue(issue_id).__dict__, "state": "Done"})

    async def add_comment(self, issue_id: str, body: str) -> SimpleNamespace:
        self.comments.append(body)
        return SimpleNamespace(id="c-1")

    async def close(self, timeout_seconds: float = 30.0) -> None:
        del timeout_seconds
        self.closed = True


class _Resolver:
    def resolve_state_id(self, ticket_id: str, state: str) -> str:
        return "state-id"


class _Client:
    """One client over the shared ticket state; closed after its call, as the real one is."""

    def __init__(self, state: _Tracker) -> None:
        self._state = state
        self._closed = False

    async def get_issue(self, issue_id: str) -> SimpleNamespace:
        if self._closed:
            raise RuntimeError("client reused after close")
        return await self._state.get_issue(issue_id)

    async def update_issue(
        self, issue_id: str, updates: dict[str, str]
    ) -> SimpleNamespace:
        if self._closed:
            raise RuntimeError("client reused after close")
        return await self._state.update_issue(issue_id, updates)

    async def add_comment(self, issue_id: str, body: str) -> SimpleNamespace:
        return await self._state.add_comment(issue_id, body)

    async def close(self, timeout_seconds: float = 30.0) -> None:
        del timeout_seconds
        self._closed = True


class _Handler(HandlerCreateTicket):
    def __init__(self, state: _Tracker) -> None:
        super().__init__(state_resolver=_Resolver())
        self._ticket_state = state

    def _get_tracker(self) -> _Client:
        return _Client(self._ticket_state)

    def _get_history_reader(self) -> _Tracker:
        return self._ticket_state

    def _get_chain_reader(self) -> NoReturn:
        raise RuntimeError("no live Linear read in a unit test")


def _handler(tracker: _Tracker) -> HandlerCreateTicket:
    return _Handler(tracker)


def _append(**kw: object) -> ModelCreateTicketRequest:
    base: dict[str, object] = {
        "operation": "append_criteria",
        "ticket_id": "OMN-91002",
        "criterion_label": "AC2",
        "criterion_line": _AC2,
        "requesting_principal": "worker",
    }
    base.update(kw)
    return ModelCreateTicketRequest.model_validate(base)


def test_compact_result_append_criteria_has_hashes_and_added_lines_not_the_body() -> (
    None
):
    tracker = _Tracker()
    result = _handler(tracker).handle(_append())
    assert result.ok is True
    assert result.ticket_id == "OMN-91002"
    assert result.description_body == ""
    assert result.description_sha256_before == _sha(_BODY)
    assert result.description_sha256_after == _sha(tracker.description)
    assert result.description_sha256_before != result.description_sha256_after
    assert result.lines_added == [_AC2]
    assert "secret body text" not in result.model_dump_json()


def test_compact_result_comment_and_transition_and_list_open_echo_no_description() -> (
    None
):
    tracker = _Tracker()
    handler = _handler(tracker)
    comment = handler.handle(
        ModelCreateTicketRequest.model_validate(
            {
                "operation": "comment",
                "ticket_id": "OMN-91002",
                "body": "actor: x (sonnet)\nhello",
                "requesting_principal": "worker",
            }
        )
    )
    assert comment.ok is True
    assert comment.description_body == ""
    assert comment.lines_added == []


def test_compact_result_transition_has_no_description_and_ok() -> None:
    tracker = _Tracker(assignee="worker")
    result = _handler(tracker).handle(
        ModelCreateTicketRequest.model_validate(
            {
                "operation": "transition",
                "ticket_id": "OMN-91002",
                "state": "Backlog",
                "requesting_principal": "worker",
            }
        )
    )
    assert result.ok is True
    assert result.description_body == ""
    assert (
        result.description_sha256_before
        == result.description_sha256_after
        == _sha(_BODY)
    )
    assert "secret body text" not in result.model_dump_json()


def test_read_returns_description_when_asked_and_no_other_operation_echoes_it() -> None:
    tracker = _Tracker(assignee="worker")
    handler = _handler(tracker)
    read = handler.handle(
        ModelCreateTicketRequest.model_validate(
            {"operation": "read", "ticket_id": "OMN-91002"}
        )
    )
    assert read.description_body == _BODY
    others = [
        _append(),
        ModelCreateTicketRequest.model_validate(
            {
                "operation": "comment",
                "ticket_id": "OMN-91002",
                "body": "x",
                "requesting_principal": "worker",
            }
        ),
        ModelCreateTicketRequest.model_validate(
            {
                "operation": "transition",
                "ticket_id": "OMN-91002",
                "state": "Backlog",
                "requesting_principal": "worker",
            }
        ),
    ]
    for request in others:
        assert handler.handle(request).description_body == "", request.operation


def test_assignee_refusal_append_and_transition_to_another_principals_ticket() -> None:
    for payload in (
        {
            "operation": "append_criteria",
            "criterion_label": "AC2",
            "criterion_line": _AC2,
        },
        {"operation": "transition", "state": "Done"},
    ):
        tracker = _Tracker(assignee="someone-else")
        result = _handler(tracker).handle(
            ModelCreateTicketRequest.model_validate(
                {"ticket_id": "OMN-91002", "requesting_principal": "worker", **payload}
            )
        )
        assert result.ok is False, payload
        assert result.status == "refused"
        assert result.refusal == "assigned_to_other_principal"
        assert result.finding_codes == ["assignee_refusal"]
        assert tracker.updates == []


def test_assignee_refusal_applies_when_no_principal_is_named() -> None:
    tracker = _Tracker(assignee="someone-else")
    result = _handler(tracker).handle(
        ModelCreateTicketRequest.model_validate(
            {"operation": "transition", "ticket_id": "OMN-91002", "state": "Done"}
        )
    )
    assert result.ok is False
    assert tracker.updates == []


def test_assignee_comment_admitted_on_a_ticket_assigned_to_someone_else() -> None:
    tracker = _Tracker(assignee="someone-else")
    result = _handler(tracker).handle(
        ModelCreateTicketRequest.model_validate(
            {
                "operation": "comment",
                "ticket_id": "OMN-91002",
                "body": "actor: x (sonnet)\nnote",
                "requesting_principal": "worker",
            }
        )
    )
    assert result.ok is True
    assert result.status == "commented"
    assert tracker.comments == ["actor: x (sonnet)\nnote"]


def test_assignee_matching_principal_and_unassigned_are_admitted() -> None:
    for assignee in ("worker", ""):
        tracker = _Tracker(assignee=assignee)
        result = _handler(tracker).handle(_append())
        assert result.ok is True, assignee
        assert result.status == "criteria_appended"


_ADMITTED_ENV = "ONEX_TICKET_WRITE_ADMITTED_ASSIGNEES"


def test_assignee_admitted_set_admits_append_with_no_principal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(_ADMITTED_ENV, "Other-Name, Operator-Name")
    tracker = _Tracker(assignee="operator-name")
    result = _handler(tracker).handle(_append(requesting_principal=""))
    assert result.ok is True
    assert result.status == "criteria_appended"
    assert tracker.updates != []


def test_assignee_outside_admitted_set_is_still_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(_ADMITTED_ENV, "operator-name")
    tracker = _Tracker(assignee="someone-else")
    result = _handler(tracker).handle(_append(requesting_principal=""))
    assert result.ok is False
    assert result.refusal == "assigned_to_other_principal"
    assert tracker.updates == []


def test_assignee_admitted_set_admits_transition(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(_ADMITTED_ENV, "operator-name")
    tracker = _Tracker(assignee="operator-name")
    result = _handler(tracker).handle(
        ModelCreateTicketRequest.model_validate(
            {"operation": "transition", "ticket_id": "OMN-91002", "state": "Done"}
        )
    )
    assert result.ok is True
    assert tracker.updates != []
    other = _Tracker(assignee="someone-else")
    refused = _handler(other).handle(
        ModelCreateTicketRequest.model_validate(
            {"operation": "transition", "ticket_id": "OMN-91002", "state": "Done"}
        )
    )
    assert refused.ok is False
    assert other.updates == []


def test_assignee_empty_admitted_set_changes_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for value in (None, "", " , "):
        if value is None:
            monkeypatch.delenv(_ADMITTED_ENV, raising=False)
        else:
            monkeypatch.setenv(_ADMITTED_ENV, value)
        tracker = _Tracker(assignee="operator-name")
        result = _handler(tracker).handle(_append(requesting_principal=""))
        assert result.ok is False, value
        assert result.refusal == "assigned_to_other_principal"
        assert tracker.updates == []
