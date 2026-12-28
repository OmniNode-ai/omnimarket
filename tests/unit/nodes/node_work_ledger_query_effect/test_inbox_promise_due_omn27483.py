# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The inbox read returns promises with a due time and an overdue mark (OMN-27483).

A promise is a MSG a lane sends to itself with a ``due=`` cell; an ``after=`` or
``until=`` cell with no ``due=`` makes it conditional, and an ACK closes it.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import cast

import pytest

from omnimarket.models.work_ledger_query import (
    EnumWorkLedgerQueryKind,
    ModelWorkLedgerInboxEntry,
    ModelWorkLedgerQueryResult,
    ModelWorkLedgerStateEntity,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.handler_work_ledger_query import (
    HandlerWorkLedgerQuery,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.work_ledger_query_inmemory import (
    InMemoryWorkLedgerQueryReader,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.work_ledger_query_reader import (
    ProtocolWorkLedgerQueryReader,
)
from tests.unit.nodes.node_work_ledger_query_effect.state_fixtures import (
    NOW,
    FakeStateReader,
    node,
    record,
    request,
)

pytestmark = pytest.mark.unit

_LANE = "lane-p"


def _msg(minute: int, msg_id: str, cells: str, text: str) -> str:
    middle = f" | {cells}" if cells else ""
    return (
        f"2026-11-01T11:{minute:02d}:00Z | MSG | from={_LANE} | to={_LANE} "
        f"| id={msg_id}{middle} | {text}"
    )


# NOW is 2026-11-02T03:00:00Z. The pending row is written first, so the answer
# must move the overdue row above it.
_PENDING = _msg(0, "p-pending", "due=2026-11-03T09:00:00Z", "report the lab result")
_OVERDUE = _msg(1, "p-overdue", "due=2026-11-01T18:00:00Z", "read the CI verdict")
_CONDITIONAL = _msg(
    2, "p-conditional", "after=omnimarket#7", "redeploy when the change lands"
)
_ACKED = _msg(3, "p-acked", "due=2026-11-01T12:00:00Z", "post the summary")
_ACK = f"2026-11-01T12:30:00Z | ACK | lane={_LANE} | re=p-acked | posted the summary"


def _ledger(*rows: str) -> ModelWorkLedgerQueryResult:
    reader = InMemoryWorkLedgerQueryReader(now=lambda: NOW)
    for index, row in enumerate(rows):
        assert reader.ingest({"raw_row": row, "row_id": f"row-{index}"})
    handler = HandlerWorkLedgerQuery(
        reader=cast(ProtocolWorkLedgerQueryReader, reader), now=lambda: NOW
    )
    result = handler.handle(request(EnumWorkLedgerQueryKind.INBOX, lane=_LANE))
    assert result.status == "ok", result.error
    return result


def _fixture() -> dict[str, ModelWorkLedgerInboxEntry]:
    result = _ledger(_PENDING, _OVERDUE, _CONDITIONAL, _ACKED, _ACK)
    return {
        entry.row.text.split("| id=")[1].split(" ")[0]: entry
        for entry in result.inbox[0].entries
    }


def _line(result: ModelWorkLedgerQueryResult, msg_id: str) -> str:
    return next(line for line in result.lines if f"id={msg_id} " in line)


def test_inbox_overdue_promise_is_marked_and_listed_first() -> None:
    result = _ledger(_PENDING, _OVERDUE, _CONDITIONAL, _ACKED, _ACK)
    first = result.inbox[0].entries[0]

    assert "id=p-overdue" in first.row.text
    assert (first.due, first.overdue, first.promise) == (
        "2026-11-01T18:00:00Z",
        True,
        "overdue",
    )
    assert "due=2026-11-01T18:00:00Z OVERDUE" in _line(result, "p-overdue")
    assert result.lines[1] == _line(result, "p-overdue")


def test_inbox_future_and_conditional_promise_are_pending_and_conditional() -> None:
    result = _ledger(_PENDING, _OVERDUE, _CONDITIONAL, _ACKED, _ACK)
    entries = _fixture()

    pending = entries["p-pending"]
    assert (pending.due, pending.overdue, pending.promise) == (
        "2026-11-03T09:00:00Z",
        False,
        "pending",
    )
    assert "due=2026-11-03T09:00:00Z pending" in _line(result, "p-pending")

    conditional = entries["p-conditional"]
    assert (conditional.due, conditional.overdue, conditional.promise) == (
        None,
        False,
        "conditional",
    )
    assert conditional.condition == "after=omnimarket#7"
    line = _line(result, "p-conditional")
    assert "conditional after=omnimarket#7" in line
    assert line.endswith("redeploy when the change lands")


def test_inbox_acked_promise_closed_is_omitted() -> None:
    result = _ledger(_PENDING, _OVERDUE, _CONDITIONAL, _ACKED, _ACK)

    assert set(_fixture()) == {"p-overdue", "p-pending", "p-conditional"}
    assert result.matched == 3
    assert not any("p-acked" in line for line in result.lines)
    # The control: with no ACK the same row is listed, and it is overdue.
    unacked = _ledger(_ACKED)
    assert unacked.inbox[0].entries[0].promise == "overdue"


def test_inbox_overdue_promise_leads_a_point_query_page() -> None:
    entities = tuple(
        ModelWorkLedgerStateEntity(
            entity_key=f"msg:{msg_id}",
            kind="msg",
            lane=_LANE,
            scope_to=_LANE,
            opened_at=datetime(2026, 11, 1, 11, minute, tzinfo=UTC),
            opened_row=record(raw, f"row-{msg_id}"),
        )
        for minute, msg_id, raw in (
            (0, "p-pending", _PENDING),
            (1, "p-overdue", _OVERDUE),
        )
    )
    result = node(FakeStateReader(entities)).handle(
        request(EnumWorkLedgerQueryKind.INBOX, lane=_LANE)
    )

    assert [e.promise for e in result.inbox[0].entries] == ["overdue", "pending"]
    assert "id=p-overdue " in result.lines[1]


def test_inbox_overdue_promise_unreadable_due_is_listed_with_its_text() -> None:
    result = _ledger(_msg(0, "p-bad", "due=tomorrow", "look again"))
    entry = result.inbox[0].entries[0]

    assert (entry.overdue, entry.promise, entry.condition) == (
        False,
        "conditional",
        "due=tomorrow",
    )


def test_inbox_overdue_promise_fields_are_absent_from_a_plain_message() -> None:
    result = _ledger(_msg(0, "plain", "", "please answer"))

    # A reader on an older model forbids unknown keys, so a plain entry's wire shape is unchanged.
    assert set(result.inbox[0].entries[0].model_dump()) == {"row", "needs_action"}
