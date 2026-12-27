# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""read_batch with ``complete``: states, whole children and team states, or undecided (OMN-28623).

Every case runs the node's own handler over an invented transport that records each request. The
ticket numbers and ids are invented.
"""

from __future__ import annotations

import asyncio
import copy
import threading
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from omnimarket.handlers.ticket_read_copies import TicketReadCopies
from omnimarket.models.model_ticket_io import (
    ModelCreateTicketRequest,
    ModelCreateTicketResult,
)
from omnimarket.nodes.node_create_ticket import HandlerCreateTicket
from tests.nodes.node_create_ticket.linear_wire_fake import issue, use_store

pytestmark = pytest.mark.unit

LIMITS: dict[str, object] = {
    "complete_read_max_pages": 4,
    "complete_read_timeout_s": 20,
}
ASKED = ["ZZT-902", "ZZT-901", "ZZT-903"]
STATES = [
    {"id": "st-todo", "name": "Todo", "type": "unstarted"},
    {"id": "st-done", "name": "Done", "type": "completed"},
    # Two states of one name, told apart by id and type.
    {"id": "st-review-a", "name": "Review", "type": "started"},
    {"id": "st-review-b", "name": "Review", "type": "unstarted"},
]


def page(nodes: list[dict[str, Any]], *, more: Any = False, cursor: Any = None) -> Any:
    if cursor is None and nodes:
        cursor = f"after-{nodes[-1]['id']}"
    return {"pageInfo": {"hasNextPage": more, "endCursor": cursor}, "nodes": nodes}


def child(name: str, state_type: str = "started") -> dict[str, Any]:
    return {"id": f"c-{name}", "identifier": name, "state": {"type": state_type}}


def attachment(name: str) -> dict[str, Any]:
    return {"id": f"a-{name}", "url": f"https://example.invalid/{name}"}


class World:
    """The invented tracker: per ticket a header and its pages, keyed by cursor."""

    def __init__(self) -> None:
        self.requests: list[tuple[str, dict[str, Any]]] = []
        self.headers: dict[str, dict[str, Any]] = {}
        self.children: dict[str, dict[str | None, Any]] = {}
        self.attachments: dict[str, dict[str | None, Any]] = {}
        self.states: dict[str | None, Any] = {None: page(list(STATES))}
        self.on_request: Callable[[str, dict[str, Any]], None] = lambda *_: None
        self.limited_query = ""
        self.hold: threading.Event | None = None
        self.held = threading.Event()
        self.older_answered = False
        self.closed = 0
        for number in ASKED:
            self.add(number)

    def add(self, number: str) -> None:
        self.headers[number] = {
            "id": f"uuid-{number}",
            "identifier": number,
            "updatedAt": "2026-01-02T03:04:05.000Z",
            "team": {"id": "team-z", "key": "ZZT"},
            "state": {"id": "st-todo", "name": "Todo", "type": "unstarted"},
        }
        self.children[number] = {None: page([child(f"{number}-K1")])}
        self.attachments[number] = {None: page([attachment(f"{number}-pr")])}

    async def post_graphql(
        self, query: str, variables: dict[str, object] | None = None
    ) -> httpx.Response:
        name = query.split("query ", 1)[1].split("(", 1)[0]
        given = dict(variables or {})
        self.requests.append((name, given))
        self.on_request(name, given)
        number, after = str(given.get("id")), given.get("after")
        if name == self.limited_query:
            body: dict[str, Any] = {"errors": [{"extensions": {"code": "RATELIMITED"}}]}
            return httpx.Response(429, json=body)
        if name == "GetTicketSnapshot":
            if self.hold is not None:
                self.held.set()
                await asyncio.to_thread(self.hold.wait, 10)
                self.older_answered = True
            return httpx.Response(200, json={"data": {"issue": issue(number)}})
        if name == "GetTeamStates":
            team = {"id": number, "key": "ZZT", "states": self.states.get(after)}
            return httpx.Response(200, json={"data": {"team": team}})
        found = copy.deepcopy(self.headers[number])
        if name in ("GetTicketComplete", "GetTicketChildrenPage"):
            found["children"] = self.children[number].get(after)
        if name in ("GetTicketComplete", "GetTicketAttachmentsPage"):
            found["attachments"] = self.attachments[number].get(after)
        return httpx.Response(200, json={"data": {"issue": found}})

    async def close(self, timeout_seconds: float = 30.0) -> None:
        self.closed += 1

    def names(self) -> list[str]:
        return [name for name, _ in self.requests]


def _request(ids: list[str], **fields: object) -> ModelCreateTicketRequest:
    return ModelCreateTicketRequest.model_validate(
        {"operation": "read_batch", "ticket_ids": ids, "complete": True, **fields}
    )


def _read(
    monkeypatch: pytest.MonkeyPatch,
    world: World,
    ids: list[str] | None = None,
    *,
    limits: dict[str, object] | None = LIMITS,
    copies: TicketReadCopies | None = None,
) -> ModelCreateTicketResult:
    use_store(monkeypatch, limits)
    handler = HandlerCreateTicket(
        tracker=world, read_copies=copies or TicketReadCopies()
    )
    return handler.handle(_request(ids or ASKED))


def _reads(result: ModelCreateTicketResult) -> dict[str, Any]:
    return {e.ticket_id: e.state_read for e in result.batch if e.state_read is not None}


def _only(monkeypatch: pytest.MonkeyPatch, world: World, **kwargs: Any) -> Any:
    result = _read(monkeypatch, world, ["ZZT-901"], **kwargs)
    found = result.batch[0].state_read
    assert found is not None
    assert result.batch[0].read is found.decided
    assert result.batch[0].unread_reason == found.undecided_reason
    return found


def _undecided(found: Any, reason: str) -> None:
    assert (found.decided, found.undecided_reason) == (False, reason)
    assert found.children is None
    assert found.attachment_urls is None
    assert found.state_id is None
    assert found.issue_id is None


# AC1


def test_ticket_state_read_keeps_each_number_in_the_order_asked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world = World()
    result = _read(monkeypatch, world)
    assert [e.ticket_id for e in result.batch] == ASKED
    for entry in result.batch:
        found = entry.state_read
        assert found is not None
        assert found.decided
        assert (found.issue_id, found.team_id, found.team_key) == (
            f"uuid-{entry.ticket_id}",
            "team-z",
            "ZZT",
        )
        assert found.updated_at == "2026-01-02T03:04:05.000Z"
        assert (found.state_id, found.state_name, found.state_type) == (
            "st-todo",
            "Todo",
            "unstarted",
        )
        assert [c.ticket_id for c in found.children or []] == [f"{entry.ticket_id}-K1"]
    assert world.closed == 1


def test_ticket_state_read_keeps_each_number_refuses_a_doubled_number(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world = World()
    for doubled in (["ZZT-901", "ZZT-901"], ["ZZT-901", "ZZT-0901"]):
        with pytest.raises(ValueError, match="each ticket number once"):
            _read(monkeypatch, world, doubled)
    assert world.requests == []
    # Without the field a doubled number is dropped, as before.
    plain = ModelCreateTicketRequest.model_validate(
        {"operation": "read_batch", "ticket_ids": ["ZZT-901", "ZZT-901"]}
    )
    assert plain.complete is False


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"team": {"id": "team-y", "key": "YYT"}}, "team_differs"),
        ({"identifier": "ZZT-999"}, "number_differs"),
        ({"updatedAt": ""}, "header_incomplete"),
    ],
)
def test_ticket_state_read_keeps_each_number_apart_from_another_answer(
    monkeypatch: pytest.MonkeyPatch, change: dict[str, Any], reason: str
) -> None:
    world = World()
    world.headers["ZZT-901"].update(change)
    result = _read(monkeypatch, world)
    reads = _reads(result)
    _undecided(reads["ZZT-901"], reason)
    assert reads["ZZT-902"].decided
    assert reads["ZZT-903"].decided


def test_ticket_state_read_keeps_each_number_leaves_plain_batch_unchanged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world = World()
    use_store(monkeypatch, None)
    handler = HandlerCreateTicket(tracker=world, read_copies=TicketReadCopies())
    result = handler.handle(
        ModelCreateTicketRequest.model_validate(
            {"operation": "read_batch", "ticket_ids": ["ZZT-901", "ZZT-901"]}
        )
    )
    assert [(e.ticket_id, e.read, e.state_read) for e in result.batch] == [
        ("ZZT-901", True, None)
    ]
    assert world.names() == ["GetTicketSnapshot"]
    wire = result.model_dump(mode="json")
    assert "team_states" not in wire
    assert "state_read" not in wire["batch"][0]
    assert "complete" not in _request_dump(ids=["ZZT-901"])


def _request_dump(ids: list[str]) -> dict[str, Any]:
    return ModelCreateTicketRequest.model_validate(
        {"operation": "read_batch", "ticket_ids": ids}
    ).model_dump(mode="json")


@pytest.mark.parametrize(
    "limits",
    [
        None,
        {"complete_read_max_pages": 4},
        {"complete_read_timeout_s": 20},
    ],
)
def test_ticket_state_read_keeps_each_number_refuses_with_a_limit_unset(
    monkeypatch: pytest.MonkeyPatch, limits: dict[str, object] | None
) -> None:
    world = World()
    result = _read(monkeypatch, world, limits=limits)
    assert not result.ok
    assert "setting not set" in result.refusal
    assert world.requests == []


# AC2


def test_connection_end_is_proven_by_an_empty_list_with_a_true_end(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world = World()
    world.children["ZZT-901"] = {None: page([])}
    world.attachments["ZZT-901"] = {None: page([])}
    found = _only(monkeypatch, world)
    assert found.decided
    assert found.children == []
    assert found.attachment_urls == []


def test_connection_end_is_proven_over_pages_with_archived_children(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world = World()
    world.children["ZZT-901"] = {
        None: page([child("ZZT-911")], more=True),
        "after-c-ZZT-911": page([child("ZZT-912", "canceled")]),
    }
    world.attachments["ZZT-901"] = {
        None: page([attachment("one")], more=True),
        "after-a-one": page([attachment("two")]),
    }
    found = _only(monkeypatch, world)
    assert found.decided
    assert [c.ticket_id for c in found.children] == ["ZZT-911", "ZZT-912"]
    assert len(found.attachment_urls) == 2
    assert world.names() == [
        "GetTicketComplete",
        "GetTicketChildrenPage",
        "GetTicketAttachmentsPage",
        "GetTeamStates",
    ]


def test_connection_end_is_proven_only_with_archived_ones_asked_for() -> None:
    from omnimarket.handlers.ticket import ticket_snapshot_query as q

    for query in (
        q.COMPLETE_TICKET_QUERY,
        q.CHILDREN_PAGE_QUERY,
        q.ATTACHMENTS_PAGE_QUERY,
        q.TEAM_STATES_QUERY,
    ):
        assert query.count("includeArchived: true") == query.count("first: ")
        assert "mutation" not in query


def _no_info(p: dict[str, Any]) -> None:
    del p["pageInfo"]


def _string_false(p: dict[str, Any]) -> None:
    p["pageInfo"]["hasNextPage"] = "false"


def _no_list(p: dict[str, Any]) -> None:
    del p["nodes"]


def _no_cursor(p: dict[str, Any]) -> None:
    p["pageInfo"] = {"hasNextPage": True, "endCursor": ""}


def _no_id(p: dict[str, Any]) -> None:
    del p["nodes"][0]["id"]


def _no_state(p: dict[str, Any]) -> None:
    del p["nodes"][0]["state"]


@pytest.mark.parametrize(
    ("damage", "reason"),
    [
        (_no_info, "children_next_page_flag_missing"),
        (_string_false, "children_next_page_flag_missing"),
        (_no_list, "children_list_missing"),
        (_no_cursor, "children_cursor_missing"),
        (_no_id, "children_node_id_missing"),
        (_no_state, "children_node_incomplete"),
    ],
)
def test_connection_end_is_proven_or_the_ticket_is_undecided(
    monkeypatch: pytest.MonkeyPatch,
    damage: Callable[[dict[str, Any]], None],
    reason: str,
) -> None:
    world = World()
    damage(world.children["ZZT-901"][None])
    _undecided(_only(monkeypatch, world), reason)


def test_connection_end_is_proven_for_attachments_too(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world = World()
    _no_info(world.attachments["ZZT-901"][None])
    _undecided(_only(monkeypatch, world), "attachments_next_page_flag_missing")


def test_connection_end_is_proven_not_by_a_missing_connection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world = World()
    world.children["ZZT-901"] = {}
    _undecided(_only(monkeypatch, world), "children_page_missing")


def test_connection_end_is_proven_not_by_a_cursor_seen_before(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world = World()
    world.children["ZZT-901"] = {
        None: page([child("ZZT-911")], more=True, cursor="same"),
        "same": page([child("ZZT-912")], more=True, cursor="same"),
    }
    _undecided(_only(monkeypatch, world), "children_cursor_repeated")


def test_connection_end_is_proven_not_by_a_child_seen_twice(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world = World()
    world.children["ZZT-901"] = {
        None: page([child("ZZT-911")], more=True, cursor="next"),
        "next": page([child("ZZT-911")], cursor="last"),
    }
    _undecided(_only(monkeypatch, world), "children_id_repeated")


def test_connection_end_is_proven_not_past_the_page_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world = World()
    world.children["ZZT-901"] = {
        None: page([child("ZZT-911")], more=True, cursor="p2"),
        "p2": page([child("ZZT-912")], cursor="p3"),
    }
    two = {**LIMITS, "complete_read_max_pages": 2}
    assert _only(monkeypatch, world, limits=two).decided
    one = {**LIMITS, "complete_read_max_pages": 1}
    _undecided(_only(monkeypatch, world, limits=one), "children_page_limit")


def test_connection_end_is_proven_not_through_a_rate_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world = World()
    world.children["ZZT-901"] = {
        None: page([child("ZZT-911")], more=True, cursor="p2"),
        "p2": page([child("ZZT-912")]),
    }
    world.limited_query = "GetTicketChildrenPage"
    _undecided(_only(monkeypatch, world), "rate_limited")


def test_connection_end_is_proven_not_through_an_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world = World()

    def _fail(name: str, _: dict[str, Any]) -> None:
        raise httpx.ConnectError("refused")

    world.on_request = _fail
    _undecided(_only(monkeypatch, world), "read_error:InfraConnectionError")


def test_connection_end_is_proven_not_past_the_time_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Slow(World):
        async def post_graphql(
            self, query: str, variables: dict[str, object] | None = None
        ) -> httpx.Response:
            await asyncio.sleep(3)
            return await super().post_graphql(query, variables)

    one = {**LIMITS, "complete_read_timeout_s": 1}
    _undecided(_only(monkeypatch, Slow(), limits=one), "time_limit")


def test_connection_end_is_proven_rate_limit_stops_the_rest_and_holds_the_node(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Blocking(World):
        async def post_graphql(
            self, query: str, variables: dict[str, object] | None = None
        ) -> httpx.Response:
            answered = await super().post_graphql(query, variables)
            if answered.status_code == 429:
                return httpx.Response(
                    429, headers={"Retry-After": "600"}, json=answered.json()
                )
            return answered

    world = Blocking()
    world.limited_query = "GetTicketComplete"
    copies = TicketReadCopies()
    limits = {**LIMITS, "read_batch_max_concurrent_reads": 1}
    result = _read(monkeypatch, world, copies=copies, limits=limits)
    assert [r.undecided_reason for r in _reads(result).values()] == ["rate_limited"] * 3
    assert len(world.requests) == 1
    assert all(e.retry_at is not None for e in result.batch)
    # The block is the node's own: the next read sends nothing.
    again = _read(monkeypatch, world, copies=copies, limits=limits)
    assert [e.unread_reason for e in again.batch] == ["rate_limited"] * 3
    assert len(world.requests) == 1


def test_connection_end_is_proven_rate_limit_with_no_return_time_stops_the_batch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world = World()
    world.limited_query = "GetTicketComplete"
    limits = {**LIMITS, "read_batch_max_concurrent_reads": 1}
    result = _read(monkeypatch, world, limits=limits)
    assert [e.unread_reason for e in result.batch] == ["rate_limited"] * 3
    assert len(world.requests) == 1


# AC3


def test_read_generation_is_its_own_beside_an_older_read_in_flight(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world = World()
    world.hold = threading.Event()
    copies = TicketReadCopies()
    use_store(monkeypatch, LIMITS)
    older = HandlerCreateTicket(tracker=world, read_copies=copies)
    plain = ModelCreateTicketRequest.model_validate(
        {"operation": "read_batch", "ticket_ids": ["ZZT-901"]}
    )
    first = threading.Thread(target=older.handle, args=(plain,))
    first.start()
    try:
        assert world.held.wait(10)
        found = _only(monkeypatch, world, copies=copies)
        # Answered while the older request is still unanswered.
        assert not world.older_answered
    finally:
        world.hold.set()
        first.join(10)
    assert found.decided
    assert world.names()[:2] == ["GetTicketSnapshot", "GetTicketComplete"]


def test_read_generation_is_its_own_and_takes_no_kept_copy() -> None:
    with pytest.raises(ValueError, match="max_age_s must be 0"):
        _request(["ZZT-901"], max_age_s=5)
    with pytest.raises(ValueError, match="only valid with operation=read_batch"):
        ModelCreateTicketRequest.model_validate(
            {"operation": "read", "ticket_id": "ZZT-901", "complete": True}
        )


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({}, ""),
        ({"updatedAt": "2026-01-02T03:04:06.000Z"}, "revision_moved"),
        ({"id": "uuid-other"}, "id_moved"),
        (
            {"state": {"id": "st-done", "name": "Done", "type": "completed"}},
            "state_moved",
        ),
    ],
)
def test_read_generation_is_its_own_first_and_last_page_agree(
    monkeypatch: pytest.MonkeyPatch, change: dict[str, Any], reason: str
) -> None:
    world = World()
    world.children["ZZT-901"] = {
        None: page([child("ZZT-911")], more=True, cursor="p2"),
        "p2": page([child("ZZT-912")]),
    }

    def _move(name: str, _: dict[str, Any]) -> None:
        if name == "GetTicketChildrenPage":
            world.headers["ZZT-901"].update(change)

    world.on_request = _move
    found = _only(monkeypatch, world)
    if reason:
        _undecided(found, reason)
    else:
        assert found.decided


# AC4


def test_team_states_match_by_id_and_keep_two_of_one_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world = World()
    world.states = {
        None: page(STATES[:2], more=True, cursor="s2"),
        "s2": page(STATES[2:]),
    }
    world.headers["ZZT-901"]["state"] = {
        "id": "st-review-b",
        "name": "Review",
        "type": "unstarted",
    }
    result = _read(monkeypatch, world)
    assert _reads(result)["ZZT-901"].decided
    (export,) = result.team_states or []
    assert (export.team_id, export.team_key, export.undecided_reason) == (
        "team-z",
        "ZZT",
        "",
    )
    assert [s.state_id for s in export.states or []] == [s["id"] for s in STATES]
    assert [s.name for s in export.states or []].count("Review") == 2
    assert export.read_at is not None
    assert export.digest is not None
    assert len(export.digest) == 64
    assert world.names().count("GetTeamStates") == 2
    # The digest follows the content, not the order of the pages.
    world.states = {None: page(list(reversed(STATES)))}
    (again,) = _read(monkeypatch, world).team_states or []
    assert again.digest == export.digest
    world.states = {None: page(STATES[:3])}
    (fewer,) = _read(monkeypatch, world).team_states or []
    assert fewer.digest != export.digest


@pytest.mark.parametrize(
    ("state", "reason"),
    [
        ({"id": "st-review-a", "name": "Review", "type": "started"}, ""),
        ({"id": "st-unknown", "name": "Todo", "type": "unstarted"}, "state_unknown"),
        ({"id": "st-review-a", "name": "Review", "type": "unstarted"}, "state_differs"),
        ({"id": "st-todo", "name": "Done", "type": "unstarted"}, "state_differs"),
    ],
)
def test_team_states_match_by_id_with_name_and_type(
    monkeypatch: pytest.MonkeyPatch, state: dict[str, str], reason: str
) -> None:
    world = World()
    world.headers["ZZT-901"]["state"] = state
    found = _only(monkeypatch, world)
    if reason:
        _undecided(found, reason)
    else:
        assert found.decided


def test_team_states_match_by_id_only_when_the_export_is_whole(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world = World()
    world.states = {None: page(list(STATES), more=True, cursor="s2")}
    result = _read(monkeypatch, world, ["ZZT-901"])
    (export,) = result.team_states or []
    assert (export.states, export.digest) == (None, None)
    assert export.undecided_reason == "page_missing"
    found = result.batch[0].state_read
    _undecided(found, "team_states_page_missing")
