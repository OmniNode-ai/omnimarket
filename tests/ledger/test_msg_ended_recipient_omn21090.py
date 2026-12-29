# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-21090 AC10: the append service refuses a MSG that no recipient can read.

The handler runs as the serve binds it, on the database port held in memory: no clock and no live service.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any, NoReturn
from uuid import uuid4

import pytest

from omnimarket.models.model_lane_open_claim import ModelLaneHistoryFact
from omnimarket.models.work_ledger_append import (
    EnumLedgerAppendMode,
    EnumWorkLedgerAppendStatus,
    ModelWorkLedgerAppendReceipt,
    ModelWorkLedgerAppendRequest,
)
from omnimarket.nodes.node_work_ledger_append_effect.adapters.database_flip import (
    PostgresLedgerStore,
)
from omnimarket.nodes.node_work_ledger_append_effect.adapters.in_memory_bus_ledger import (
    InMemoryBusLedgerJudge,
    InMemoryBusLedgerStore,
)
from omnimarket.nodes.node_work_ledger_append_effect.handlers.handler_work_ledger_append_effect import (
    HandlerWorkLedgerAppendEffect,
)
from omnimarket.nodes.node_work_ledger_append_effect.handlers.ledger_flip_fence import (
    LedgerFlipFence,
)

pytestmark = pytest.mark.unit

_HISTORY = (
    ("CLAIM", "2026-01-01T00:00:00Z", "lane=done | parent=boss"),
    ("TERMINAL", "2026-01-01T01:00:00Z", "lane=done | outcome=done"),
    ("CLAIM", "2026-01-01T00:00:00Z", "lane=gone"),
    ("TERMINAL", "2026-01-01T02:00:00Z", "lane=gone | outcome=partial"),
    ("CLAIM", "2026-01-01T02:00:00Z", "lane=back"),
    ("TERMINAL", "2026-01-01T03:00:00Z", "lane=back | outcome=done"),
    ("CLAIM", "2026-01-01T04:00:00Z", "lane=back"),
    # A relaunched lane: the late TERMINAL of the first run names the first CLAIM.
    ("CLAIM", "2026-01-01T02:00:00Z", "lane=again"),
    ("CLAIM", "2026-01-01T04:00:00Z", "lane=again"),
    (
        "TERMINAL",
        "2026-01-01T05:00:00Z",
        "lane=again | closes-CLAIM=2026-01-01T02:00:00Z",
    ),
)


class _UnreadableStore(InMemoryBusLedgerStore):
    def lane_history(self, lanes: Sequence[str]) -> tuple[ModelLaneHistoryFact, ...]:
        raise RuntimeError("read is down")


class _NoFile:
    """A serve on the database alone has no ledger file."""

    def read_text(self) -> str:
        raise FileNotFoundError("no ledger file")


def _serve(
    store: InMemoryBusLedgerStore | None = None,
) -> tuple[HandlerWorkLedgerAppendEffect, InMemoryBusLedgerStore]:
    store = store or InMemoryBusLedgerStore()
    for row_type, ts, cells in _HISTORY:
        store.append(uuid4(), 1, f"{ts} | {row_type} | {cells} | text\n")
    handler = HandlerWorkLedgerAppendEffect(
        host_name="serve",
        writer_principals=["writer"],
        reader=_NoFile(),
        fence=LedgerFlipFence(EnumLedgerAppendMode.BUS),
        bus_store=store,
        bus_judge=InMemoryBusLedgerJudge(),
    )
    return handler, store


def _send(
    handler: HandlerWorkLedgerAppendEffect,
    cells: str,
    request: ModelWorkLedgerAppendRequest | None = None,
) -> tuple[ModelWorkLedgerAppendReceipt, ModelWorkLedgerAppendRequest]:
    if request is None:
        request_id = uuid4()
        request = ModelWorkLedgerAppendRequest(
            request_id=request_id,
            rows=f"2026-01-02T00:00:00Z | MSG | from=writer | {cells} | req={request_id} | do it\n",
            requested_by_lane="writer",
            requesting_host="serve",
            requested_at=datetime(2026, 1, 2, tzinfo=UTC),
        )
    return handler.handle(request, writer_principal="writer"), request


def test_every_recipient_ended_is_refused_and_nothing_lands() -> None:
    handler, store = _serve()
    head = store.head

    receipt, _ = _send(handler, "to=done,gone")

    assert receipt.status is EnumWorkLedgerAppendStatus.REFUSED
    assert receipt.exit_code == 65
    assert "done ended 2026-01-01T01:00:00Z parent=boss" in receipt.message
    assert "gone ended 2026-01-01T02:00:00Z parent=none" in receipt.message
    assert store.head == head


@pytest.mark.parametrize("other", ["back", "again", "never-claimed"])
def test_one_readable_recipient_appends_and_names_the_ended_one(other: str) -> None:
    handler, store = _serve()
    head = store.head

    receipt, _ = _send(handler, f"to=done,{other}")

    assert receipt.status is EnumWorkLedgerAppendStatus.ACCEPTED
    assert "done ended 2026-01-01T01:00:00Z parent=boss" in receipt.message
    assert other not in receipt.message
    assert store.head == head + 1


@pytest.mark.parametrize(
    "cells", ["to=back", "to=never-claimed", "to=done | re=2026-01-01T00:00:00Z-done"]
)
def test_live_unclaimed_and_reply_pass_without_a_note(cells: str) -> None:
    handler, _ = _serve()

    receipt, _ = _send(handler, cells)

    assert receipt.status is EnumWorkLedgerAppendStatus.ACCEPTED
    assert receipt.message == ""


def test_a_failed_read_appends_and_says_the_check_did_not_run() -> None:
    handler, store = _serve(_UnreadableStore())
    head = store.head

    receipt, _ = _send(handler, "to=done")

    assert receipt.status is EnumWorkLedgerAppendStatus.ACCEPTED
    assert "recipient check did not run" in receipt.message
    assert store.head == head + 1


def test_a_redelivery_after_the_lane_ended_is_still_a_duplicate() -> None:
    handler, store = _serve()
    _, request = _send(handler, "to=back")
    store.append(
        uuid4(),
        1,
        "2026-01-03T00:00:00Z | TERMINAL | lane=back | outcome=done | text\n",
    )

    receipt, _ = _send(handler, "", request)

    assert receipt.status is EnumWorkLedgerAppendStatus.DUPLICATE


class _File:
    def read_text(self) -> str:
        return "".join(
            f"{ts} | {row_type} | {cells} | text\n" for row_type, ts, cells in _HISTORY
        )


class _NeverAppends:
    def append(self, rows: str) -> NoReturn:
        raise AssertionError(f"appended {rows}")


def test_a_serve_on_the_file_refuses_before_its_append_command() -> None:
    handler = HandlerWorkLedgerAppendEffect(
        host_name="serve",
        writer_principals=["writer"],
        reader=_File(),
        runner=_NeverAppends(),
    )

    receipt, _ = _send(handler, "to=done")

    assert receipt.status is EnumWorkLedgerAppendStatus.REFUSED
    assert "msg-recipients-ended" in receipt.message


def test_only_the_second_message_to_an_ended_lane_refuses_the_request() -> None:
    handler, store = _serve()
    head = store.head
    request_id = uuid4()
    rows = "".join(
        f"2026-01-02T00:00:0{n}Z | MSG | from=writer | to={lane} | req={request_id} | do it\n"
        for n, lane in enumerate(("back", "done"))
    )
    request = ModelWorkLedgerAppendRequest(
        request_id=request_id,
        rows=rows,
        requested_by_lane="writer",
        requesting_host="serve",
        requested_at=datetime(2026, 1, 2, tzinfo=UTC),
    )

    receipt = handler.handle(request, writer_principal="writer")

    assert receipt.status is EnumWorkLedgerAppendStatus.REFUSED
    assert "done ended 2026-01-01T01:00:00Z parent=boss" in receipt.message
    assert store.head == head


class _Table:
    """``work_ledger_rows`` on a real SQL engine, under the columns of its migration."""

    def __init__(self) -> None:
        self.db = sqlite3.connect(":memory:", check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute(
            "CREATE TABLE work_ledger_rows (ledger_id TEXT, ledger_seq INTEGER, "
            "row_ts TEXT, row_type TEXT, row_lane TEXT, raw_row TEXT)"
        )
        history = [row for row in _HISTORY if row[2].split(" ")[0] != "lane=again"]
        for seq, (row_type, ts, cells) in enumerate(history):
            self.db.execute(
                "INSERT INTO work_ledger_rows VALUES (?, ?, ?, ?, ?, ?)",
                (
                    "rolling-work-ledger",
                    seq,
                    ts,
                    row_type,
                    cells.split(" ")[0].removeprefix("lane="),
                    f"{ts} | {row_type} | {cells} | text",
                ),
            )

    async def connect(self, dsn: str) -> _Table:
        return self

    async def fetch(self, sql: str, *args: Any) -> list[sqlite3.Row]:
        # The schema prefix and the array parameter are the two things this engine spells otherwise.
        statement = sql.replace("omninode_internal.", "").replace(
            "= ANY($2::text[])", "IN (SELECT value FROM json_each($2))"
        )
        values = [json.dumps(a) if isinstance(a, list) else a for a in args]
        named = {str(n): value for n, value in enumerate(values, start=1)}
        return self.db.execute(statement, named).fetchall()

    async def close(self) -> None:
        return None


class _DatabaseReads(InMemoryBusLedgerStore):
    """The bus store port whose lane read is the database serve's own."""

    def __init__(self) -> None:
        super().__init__()
        self.database = PostgresLedgerStore(
            "dsn",
            latest_row_types=frozenset(),
            window_hours=24,
            connect=_Table().connect,
        )

    def lane_history(self, lanes: Sequence[str]) -> tuple[ModelLaneHistoryFact, ...]:
        return self.database.lane_history(lanes)


@pytest.mark.parametrize(
    ("to", "status"),
    [
        ("done", EnumWorkLedgerAppendStatus.REFUSED),
        ("done,back", EnumWorkLedgerAppendStatus.ACCEPTED),
    ],
)
def test_the_database_read_names_the_ended_lane(
    to: str, status: EnumWorkLedgerAppendStatus
) -> None:
    handler, _ = _serve(_DatabaseReads())

    receipt, _sent = _send(handler, f"to={to}")

    assert receipt.status is status
    assert "done ended 2026-01-01T01:00:00Z parent=boss" in receipt.message
    assert "back ended" not in receipt.message
