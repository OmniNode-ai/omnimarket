# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28668: the ticket node answers how a ticket read when it was created.

Every case goes through the real node handler and the real ticket core; only the
tracker's HTTP answers are recorded here. All ticket text is invented.
"""

from __future__ import annotations

import asyncio
import contextlib
import email.message
import io
import json
import threading
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

import pytest
from click.testing import CliRunner
from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope
from omnibase_core.runtime.runtime_dispatch import RuntimeDispatch
from omnibase_core.runtime.transport.runtime_in_memory_broker import InMemoryBroker
from omnibase_core.runtime.transport.runtime_in_memory_transport import (
    InMemoryTransport,
)
from omnibase_infra.runtime.auto_wiring.discovery import discover_contracts_from_paths
from omnibase_infra.runtime.core_runtime.dlq_resolver import derive_canonical_dlq_topic
from omnibase_infra.runtime.core_runtime.routing_map_builder import build_routing_map
from pydantic import ValidationError

from omnimarket.handlers.ticket import ticket_cli
from omnimarket.handlers.ticket_read_copies import TicketReadCopies
from omnimarket.inference.secret_store_resolver import SecretStoreConfigurationError
from omnimarket.models.model_ticket_io import ModelCreateTicketRequest
from omnimarket.models.secret_store.model_secret_resolution_error import (
    SecretResolutionError,
)
from omnimarket.models.ticket_write_io import ModelTicketWriteRequest
from omnimarket.nodes.node_create_ticket import HandlerCreateTicket
from omnimarket.nodes.node_linear_ticket_write_effect.handlers.handler_linear_ticket_write import (
    HandlerLinearTicketWriteEffect,
)
from omnimarket.occ_creation_revision import select_creation_revision
from omnimarket.occ_criterion_normalizer import rich_text_comparison_text
from omnimarket.occ_criterion_units import DEFAULT_CRITERION_POLICY, criterion_units

pytestmark = pytest.mark.unit

_CONTRACT = Path(__file__).resolve().parents[1] / "contract.yaml"
CREATED = "2026-03-04T05:06:07.123Z"
LATER = "2026-03-05T00:00:00.000Z"
PRESENT = "PRESENT TEXT written after the ticket was made"


def _text(value: str) -> dict[str, Any]:
    return {"type": "text", "text": value}


def _para(value: str) -> dict[str, Any]:
    return {"type": "paragraph", "content": [_text(value)]}


def _doc(*blocks: dict[str, Any]) -> dict[str, Any]:
    return {"type": "doc", "content": list(blocks)}


def _todo(value: str, *extra: dict[str, Any]) -> dict[str, Any]:
    return {"type": "todo_item", "content": [_para(value), *extra]}


def _todo_list(*items: dict[str, Any]) -> dict[str, Any]:
    return {"type": "todo_list", "content": list(items)}


FIRST = _doc(_para("the first wording"))


def _rev(at: object = CREATED, content: object = FIRST) -> dict[str, Any]:
    return {
        "id": "r",
        "contentDataSnapshotAt": at,
        "actorIds": [],
        "contentData": content,
    }


@dataclass
class Ticket:
    """What the recorded tracker answers for one ticket."""

    history: object = None
    created: object = CREATED
    returned_identifier: str | None = None
    issue_errors: bool = False
    history_errors: bool = False
    no_issue: bool = False
    no_document: bool = False
    no_history_field: bool = False
    issue_status: int = 200
    history_status: int = 200
    status_body: dict[str, object] | None = None
    issue_gate: threading.Event | None = None
    history_gate: threading.Event | None = None

    def __post_init__(self) -> None:
        if self.history is None:
            self.history = [_rev(), _rev(LATER, _doc(_para(PRESENT)))]


class Tracker:
    """The tracker's GraphQL endpoint, recorded at the gateway's own HTTP call."""

    def __init__(
        self, monkeypatch: pytest.MonkeyPatch, tickets: dict[str, Ticket]
    ) -> None:
        self.tickets = tickets
        self.requests: list[tuple[str, str]] = []
        self.queries: list[str] = []
        self.arrived: dict[tuple[str, str], threading.Event] = {}
        self._lock = threading.Lock()
        monkeypatch.setattr(urllib.request, "urlopen", self._urlopen)
        monkeypatch.setattr(
            HandlerCreateTicket, "_linear_api_key", lambda _self: "recorded-key"
        )

    def event(self, kind: str, ticket_id: str) -> threading.Event:
        with self._lock:
            return self.arrived.setdefault((kind, ticket_id), threading.Event())

    def _urlopen(
        self, request: urllib.request.Request, timeout: float = 0
    ) -> io.BytesIO:
        assert isinstance(request.data, bytes)
        payload = json.loads(request.data)
        query = str(payload["query"])
        self.queries.append(query)
        key = str(payload["variables"]["id"])
        if "documentContentHistory" in query:
            kind, ticket_id = "history", key.removeprefix("doc-")
        else:
            kind, ticket_id = "issue", key
        ticket = self.tickets[ticket_id]
        with self._lock:
            self.requests.append((kind, ticket_id))
        self.event(kind, ticket_id).set()
        gate = ticket.history_gate if kind == "history" else ticket.issue_gate
        if gate is not None:
            assert gate.wait(10)
        status = ticket.history_status if kind == "history" else ticket.issue_status
        if status != 200:
            message = email.message.Message()
            if status == 429:  # the body-code answer names no time
                message["Retry-After"] = "120"
            body = io.BytesIO(json.dumps(ticket.status_body or {}).encode())
            raise urllib.error.HTTPError(
                request.full_url, status, "refused", message, body
            )
        answer: dict[str, Any]
        if kind == "issue":
            issue = {
                "id": f"uuid-{ticket_id}",
                "identifier": ticket.returned_identifier or ticket_id,
                "createdAt": ticket.created,
                "description": PRESENT,
                "creator": {"id": "u"},
                "documentContent": None
                if ticket.no_document
                else {"id": f"doc-{ticket_id}"},
            }
            answer = {"data": {"issue": None if ticket.no_issue else issue}}
            if ticket.issue_errors:
                answer["errors"] = [{"message": "partial"}]
        else:
            container = {} if ticket.no_history_field else {"history": ticket.history}
            answer = {"data": {"documentContentHistory": container}}
            if ticket.history_errors:
                answer["errors"] = [{"message": "partial"}]
        return io.BytesIO(json.dumps(answer).encode())


def _effect(
    copies: TicketReadCopies | None = None,
) -> HandlerLinearTicketWriteEffect:
    kept = copies or TicketReadCopies()

    def factory(lane: str) -> HandlerCreateTicket:
        return HandlerCreateTicket(lane_id=lane, read_copies=kept)

    return HandlerLinearTicketWriteEffect(handler_factory=factory)


def _request(*ids: str, **fields: object) -> ModelTicketWriteRequest:
    return ModelTicketWriteRequest.model_validate(
        {
            "operation": "read_first_text",
            "ticket_ids": list(ids),
            "correlation_id": str(uuid4()),
            "requested_by_lane": "lane-a",
            "idempotency_key": "first-text",
            **fields,
        }
    )


async def _answers(*ids: str, **fields: object) -> list[Any]:
    terminal: Any = await _effect().handle(_request(*ids, **fields))
    assert terminal.outcome == "completed", terminal
    return list(terminal.result.first_texts)


async def _one(monkeypatch: pytest.MonkeyPatch, ticket: Ticket) -> tuple[Any, Tracker]:
    tracker = Tracker(monkeypatch, {"OMN-1": ticket})
    (answer,) = await _answers("OMN-1")
    return answer, tracker


def _assert_refused(answer: Any, reason: str) -> None:
    assert answer.reason == reason
    assert answer.comparison_text is None
    assert answer.snapshot_at is None


# --- through the real command and typed dispatch -------------------------------


class CommandBus:
    """The CLI's bus, answered by the runtime's own contract-routed dispatch."""

    def __init__(self, effect: HandlerLinearTicketWriteEffect) -> None:
        self.effect = effect
        self.callbacks: dict[str, Callable[..., Any]] = {}

    async def subscribe(self, topic: str, *_: object, **__: object) -> Any:
        raise AssertionError(f"ticket CLI joined a consumer group on {topic}")

    async def subscribe_ungrouped(self, topic: str, on_message: Any) -> Any:
        self.callbacks[topic] = on_message

        async def unsubscribe() -> None:
            del self.callbacks[topic]

        return unsubscribe

    async def publish(
        self, topic: str, key: object, value: bytes, headers: object = None
    ) -> None:
        manifest = discover_contracts_from_paths([_CONTRACT])
        assert not manifest.errors
        terminal = manifest.contracts[0].terminal_event
        assert isinstance(terminal, str)
        routing = build_routing_map(
            manifest.contracts,
            frozenset([topic]),
            handler_resolver=lambda _: cast("Any", self.effect),
        )
        broker = InMemoryBroker(num_partitions=1)
        transport: Any = InMemoryTransport(
            broker=broker, group="ticket-tests", topics=[topic]
        )
        dispatch = RuntimeDispatch(
            consumer=transport,
            producer=transport,
            routing_map=routing,
            dlq_topic_resolver=derive_canonical_dlq_topic,
        )
        await transport.send(topic, key=b"ticket", value=value, headers={})
        assert await dispatch.drain() == 1
        (record,) = broker.records(terminal, 0)
        answered = ModelEventEnvelope[object].model_validate_json(record.value)

        @dataclass
        class Message:
            value: bytes
            partition: int = 0
            offset: str = "0"

        await self.callbacks[terminal](Message(answered.model_dump_json().encode()))


def _command(monkeypatch: pytest.MonkeyPatch, *args: str) -> Any:
    bus = CommandBus(_effect())

    @contextlib.asynccontextmanager
    async def opened(_: object) -> Any:
        yield bus

    monkeypatch.setattr(ticket_cli, "_open_bus", opened)
    return CliRunner().invoke(
        ticket_cli.ticket_group, ["read-first", "--lane", "lane-a", *args]
    )


def test_read_first_text_command_answers_the_creation_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    Tracker(monkeypatch, {"OMN-1": Ticket()})
    result = _command(monkeypatch, "OMN-1")
    assert result.exit_code == 0, result.output
    answer = json.loads(result.output)["payload"]["result"]["first_texts"][0]
    assert answer["ticket_id"] == "OMN-1"
    assert answer["created_at"] == CREATED
    assert answer["snapshot_at"] == CREATED
    assert answer["comparison_text"] == rich_text_comparison_text(FIRST)
    assert answer["text_form"] == "rich_text_comparison_text"
    assert answer["reason"] == ""
    assert PRESENT not in result.output
    assert "recorded-key" not in result.output


async def test_read_first_text_keeps_the_tracker_times_in_full_precision(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created = "2026-03-04T05:06:07.1234567+00:00"
    snapshot = "2026-03-04T05:06:07.123456700Z"
    answer, _ = await _one(
        monkeypatch, Ticket(created=created, history=[_rev(snapshot)])
    )
    assert answer.created_at == created
    assert answer.snapshot_at == snapshot


@pytest.mark.parametrize(
    "ticket",
    [
        Ticket(issue_errors=True),
        Ticket(no_issue=True),
        Ticket(returned_identifier="OMN-2"),
        Ticket(created=None),
        Ticket(created="2026-03-04T05:06:07.123"),
        Ticket(issue_status=500),
    ],
    ids=[
        "data-beside-errors",
        "no-issue",
        "another-ticket",
        "no-creation-time",
        "no-offset",
        "http-error",
    ],
)
async def test_read_first_text_ticket_unread(
    monkeypatch: pytest.MonkeyPatch, ticket: Ticket
) -> None:
    answer, tracker = await _one(monkeypatch, ticket)
    _assert_refused(answer, "ticket_unread")
    assert [kind for kind, _ in tracker.requests] == ["issue"]


@pytest.mark.parametrize(
    "ticket",
    [
        Ticket(history_errors=True),
        Ticket(no_history_field=True),
        Ticket(history={"not": "a list"}),
        Ticket(no_document=True),
        Ticket(history_status=500),
    ],
    ids=[
        "data-beside-errors",
        "missing-field",
        "not-a-list",
        "no-document",
        "http-error",
    ],
)
async def test_read_first_text_history_unread_is_never_never_edited(
    monkeypatch: pytest.MonkeyPatch, ticket: Ticket
) -> None:
    answer, _ = await _one(monkeypatch, ticket)
    _assert_refused(answer, "history_unread")
    assert answer.created_at == CREATED


@pytest.mark.parametrize(
    "history",
    [
        [],
        [_rev(LATER)],
        [_rev("2026-03-04T05:06:07.124Z")],
        [_rev("2026-03-04T05:06:07.1230001Z")],
        [_rev("2026-03-04T05:06:07.122Z")],
    ],
    ids=[
        "empty",
        "only-later",
        "one-millisecond-later",
        "past-the-sixth-digit",
        "earlier",
    ],
)
async def test_read_first_text_no_revision_at_creation(
    monkeypatch: pytest.MonkeyPatch, history: list[Any]
) -> None:
    answer, _ = await _one(monkeypatch, Ticket(history=history))
    _assert_refused(answer, "no_revision_at_creation")


_BAD_CONTENT: dict[str, object] = {
    "missing": None,
    "a-string": "text",
    "empty-object": {},
    "not-a-document": _para("x"),
    "content-not-a-list": {"type": "doc", "content": "x"},
    "node-not-an-object": _doc(cast("Any", "x")),
    "node-without-a-type": _doc({"content": []}),
    "text-without-text": _doc({"type": "paragraph", "content": [{"type": "text"}]}),
    "attrs-not-an-object": _doc({"type": "heading", "attrs": [1], "content": []}),
}


@pytest.mark.parametrize("content", list(_BAD_CONTENT.values()), ids=list(_BAD_CONTENT))
async def test_read_first_text_malformed_content_is_never_an_empty_text(
    monkeypatch: pytest.MonkeyPatch, content: object
) -> None:
    answer, _ = await _one(monkeypatch, Ticket(history=[_rev(content=content)]))
    _assert_refused(answer, "revision_unreadable")


@pytest.mark.parametrize(
    "other",
    [
        _rev(content=None),
        _rev(at=None),
        _rev(at="yesterday"),
        _rev(at="2026-03-05T00:00:00.000"),
        "not an entry",
    ],
    ids=["bad-content", "no-time", "bad-time", "no-offset", "not-an-entry"],
)
@pytest.mark.parametrize("readable_first", [True, False], ids=["first", "last"])
async def test_read_first_text_one_unreadable_revision_refuses_beside_a_match(
    monkeypatch: pytest.MonkeyPatch, other: object, readable_first: bool
) -> None:
    history = [_rev(), other] if readable_first else [other, _rev()]
    answer, _ = await _one(monkeypatch, Ticket(history=history))
    _assert_refused(answer, "revision_unreadable")


async def test_read_first_text_two_revisions_with_the_same_content_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    answer, _ = await _one(monkeypatch, Ticket(history=[_rev(), _rev()]))
    assert answer.comparison_text == "the first wording"


@pytest.mark.parametrize(
    "second",
    [
        _doc(_para("other wording")),
        _doc(
            {
                "type": "paragraph",
                "content": [
                    {
                        "type": "text",
                        "text": "the first wording",
                        "marks": [{"type": "strong"}],
                    }
                ],
            }
        ),
    ],
    ids=["other-text", "same-projection"],
)
async def test_read_first_text_two_revisions_with_other_content_conflict(
    monkeypatch: pytest.MonkeyPatch, second: dict[str, Any]
) -> None:
    answer, _ = await _one(monkeypatch, Ticket(history=[_rev(), _rev(content=second)]))
    _assert_refused(answer, "conflicting_revisions")


async def test_read_first_text_keeps_the_marks_a_criterion_line_is_known_by(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    content = _doc(
        {
            "type": "heading",
            "attrs": {"level": 2},
            "content": [_text("Acceptance criteria")],
        },
        _todo_list(
            _todo("AC1: a holds -- falsifier: x"),
            _todo("AC2: b holds -- falsifier: y"),
        ),
    )
    answer, _ = await _one(monkeypatch, Ticket(history=[_rev(content=content)]))
    units = criterion_units(answer.comparison_text, DEFAULT_CRITERION_POLICY)
    assert [unit.label for unit in units] == ["AC1", "AC2"]


@pytest.mark.parametrize(
    "content",
    [
        _doc(
            _todo_list(
                _todo("AC1: a holds", _todo_list(_todo("AC2: b holds"))),
            )
        ),
        _doc(
            {
                "type": "table",
                "content": [
                    {
                        "type": "table_cell",
                        "content": [_todo_list(_todo("AC1: a holds"))],
                    }
                ],
            }
        ),
    ],
    ids=["list-under-a-checklist-item", "list-in-a-table"],
)
async def test_read_first_text_refuses_a_criterion_whose_marks_are_lost(
    monkeypatch: pytest.MonkeyPatch, content: dict[str, Any]
) -> None:
    answer, _ = await _one(monkeypatch, Ticket(history=[_rev(content=content)]))
    _assert_refused(answer, "revision_unreadable")


def test_read_first_text_leaves_the_old_selector_tolerance_alone() -> None:
    from datetime import UTC, datetime

    created = datetime(2026, 3, 4, 5, 6, 7, 123000, tzinfo=UTC)
    within = [_rev("2026-03-04T05:06:07.125Z")]
    past = [_rev("2026-03-04T05:06:07.126Z")]
    assert select_creation_revision(within, created) is not None
    assert select_creation_revision(past, created) is None


async def test_read_first_text_is_never_replayed_and_ignores_a_warm_copy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tracker = Tracker(monkeypatch, {"OMN-1": Ticket()})
    copies = TicketReadCopies()
    monkeypatch.setattr(
        copies, "get", lambda *_, **__: pytest.fail("the present copy was read")
    )
    effect = _effect(copies)
    for count in (2, 4):
        terminal: Any = await effect.handle(_request("OMN-1"))
        assert terminal.outcome == "completed"
        assert terminal.replayed is False
        assert len(tracker.requests) == count


async def test_read_first_text_sends_queries_and_no_write(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, tracker = await _one(monkeypatch, Ticket())
    assert len(tracker.queries) == 2
    assert all(query.lstrip().startswith("query") for query in tracker.queries)


@pytest.mark.parametrize(
    "operation",
    ["read_first_text", "an_operation_nobody_serves"],
    ids=["read-first-text", "unknown"],
)
def test_read_first_text_never_falls_through_to_a_create(operation: str) -> None:
    created: list[str] = []

    class RecordedTicketFiler:
        def create_ticket(self, **fields: object) -> tuple[str, str]:
            created.append(str(fields["title"]))
            return "OMN-9", "u"

    request = ModelCreateTicketRequest(title="must not be filed").model_copy(
        update={"operation": operation}
    )
    result = HandlerCreateTicket(linear_client=RecordedTicketFiler()).handle(request)
    assert created == []
    assert result.ok is False
    assert result.refusal.startswith("operation_not_served: ")


@pytest.mark.parametrize(
    "fields",
    [
        {"ticket_ids": []},
        {"ticket_ids": [f"OMN-{n}" for n in range(201)]},
        {"ticket_ids": ["omn-1"]},
        {"ticket_ids": ["OMN-1"], "ticket_id": "OMN-2"},
    ],
    ids=["none", "over-the-bound", "not-an-identifier", "both-forms"],
)
def test_read_first_text_request_has_the_form_of_a_batch_read(
    fields: dict[str, object],
) -> None:
    with pytest.raises(ValidationError):
        ModelCreateTicketRequest.model_validate(
            {"operation": "read_first_text", **fields}
        )


# --- AC2: a batch ----------------------------------------------------------------


async def test_first_text_batch_answers_in_request_order_and_one_failure_changes_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tickets = {
        "OMN-1": Ticket(),
        "OMN-2": Ticket(issue_errors=True),
        "OMN-3": Ticket(history=[_rev(content=_doc(_para("third")))]),
        "OMN-4": Ticket(history_errors=True),
        "OMN-5": Ticket(history=[]),
        "OMN-6": Ticket(history=[_rev(content=None)]),
        "OMN-7": Ticket(history=[_rev(), _rev(content=_doc(_para("z")))]),
        "OMN-8": Ticket(issue_status=500),
    }
    Tracker(monkeypatch, tickets)
    order = ["OMN-8", "OMN-7", "OMN-6", "OMN-5", "OMN-4", "OMN-3", "OMN-2", "OMN-1"]
    together = await _answers(*order)
    assert [a.ticket_id for a in together] == order
    assert [a.reason for a in together] == [
        "ticket_unread",
        "conflicting_revisions",
        "revision_unreadable",
        "no_revision_at_creation",
        "history_unread",
        "",
        "ticket_unread",
        "",
    ]
    for ticket_id, answer in zip(order, together, strict=True):
        assert [answer] == await _answers(ticket_id)


def _serial(monkeypatch: pytest.MonkeyPatch, bound: int) -> None:
    from omnimarket.nodes.node_linear_ticket_write_effect.handlers import (
        handler_linear_ticket_write,
    )

    monkeypatch.setattr(
        handler_linear_ticket_write, "read_batch_concurrency", lambda _path: bound
    )


@pytest.mark.parametrize(
    ("status", "body"),
    [
        (429, None),
        (400, {"errors": [{"extensions": {"code": "RATELIMITED"}}]}),
    ],
    ids=["status-429", "body-code"],
)
async def test_first_text_batch_rate_limit_between_the_two_reads_ends_the_calls(
    monkeypatch: pytest.MonkeyPatch,
    status: int,
    body: dict[str, object] | None,
) -> None:
    _serial(monkeypatch, 1)
    tracker = Tracker(
        monkeypatch,
        {
            "OMN-1": Ticket(),
            "OMN-2": Ticket(history_status=status, status_body=body),
            "OMN-3": Ticket(),
        },
    )
    first, second, third = await _answers("OMN-1", "OMN-2", "OMN-3")
    assert tracker.requests == [
        ("issue", "OMN-1"),
        ("history", "OMN-1"),
        ("issue", "OMN-2"),
        ("history", "OMN-2"),
    ]
    assert first.comparison_text == "the first wording"
    _assert_refused(second, "history_unread")
    _assert_refused(third, "ticket_unread")
    if status == 429:
        assert second.retry_at is not None
        assert third.retry_at == second.retry_at


async def test_first_text_batch_rate_limit_stops_a_history_read_already_queued(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _serial(monkeypatch, 2)
    gate = threading.Event()
    tracker = Tracker(
        monkeypatch,
        {"OMN-1": Ticket(issue_gate=gate), "OMN-2": Ticket(issue_status=429)},
    )
    from omnimarket.handlers.ticket_read_copies import TicketReadCopies as Copies

    copies = Copies()
    blocked = copies.block_until

    def block_then_release(at: Any) -> None:
        blocked(at)
        gate.set()

    monkeypatch.setattr(copies, "block_until", block_then_release)
    terminal: Any = await _effect(copies).handle(_request("OMN-1", "OMN-2"))
    first, second = terminal.result.first_texts
    assert [r for r in tracker.requests if r[0] == "history"] == []
    _assert_refused(first, "history_unread")
    _assert_refused(second, "ticket_unread")
    assert first.retry_at is not None


async def test_first_text_batch_reads_no_more_tickets_at_once_than_the_bound(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _serial(monkeypatch, 2)
    gate = threading.Event()
    ids = [f"OMN-{n}" for n in range(1, 6)]
    tracker = Tracker(monkeypatch, {t: Ticket(issue_gate=gate) for t in ids})
    seen: list[int] = []

    def release() -> None:
        assert tracker.event("issue", "OMN-2").wait(5)
        threading.Event().wait(0.2)
        seen.append(len(tracker.requests))
        gate.set()

    thread = threading.Thread(target=release)
    thread.start()
    answers = await _answers(*ids)
    thread.join()
    assert seen == [2]
    assert [a.ticket_id for a in answers] == ids


@pytest.mark.parametrize(
    "error",
    [SecretResolutionError, SecretStoreConfigurationError],
    ids=["resolution", "configuration"],
)
async def test_first_text_batch_unresolved_key_is_a_failed_batch_never_an_unread_ticket(
    monkeypatch: pytest.MonkeyPatch, error: type[Exception]
) -> None:
    tracker = Tracker(monkeypatch, {"OMN-1": Ticket(), "OMN-2": Ticket()})

    def unresolved(_self: HandlerCreateTicket) -> str:
        raise error("unresolved")

    monkeypatch.setattr(HandlerCreateTicket, "_linear_api_key", unresolved)
    terminal: Any = await _effect().handle(_request("OMN-1", "OMN-2"))
    assert terminal.outcome == "failed"
    assert terminal.reason == "secret_unavailable"
    assert not hasattr(terminal, "result")
    assert tracker.requests == []


async def test_first_text_batch_one_hung_ticket_is_unread_and_the_others_are_answered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _serial(monkeypatch, 1)
    gate = threading.Event()
    Tracker(
        monkeypatch,
        {
            "OMN-1": Ticket(issue_gate=gate),
            "OMN-2": Ticket(),
            "OMN-3": Ticket(),
        },
    )
    try:
        answers = await asyncio.wait_for(
            _answers("OMN-1", "OMN-2", "OMN-3", read_timeout_s=1.0), 8
        )
    finally:
        gate.set()
    assert [a.ticket_id for a in answers] == ["OMN-1", "OMN-2", "OMN-3"]
    _assert_refused(answers[0], "ticket_unread")
    for answer in answers[1:]:
        assert answer.reason == ""
        assert answer.comparison_text == "the first wording"
