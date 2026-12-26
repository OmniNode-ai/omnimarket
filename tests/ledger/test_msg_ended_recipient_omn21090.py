# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-21090 AC10: the append service refuses a MSG that no recipient can read.

The handler runs as the serve binds it, on the database port held in memory: no clock and no live service.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import NoReturn
from uuid import uuid4

import pytest

from omnimarket.models.work_ledger_append import (
    EnumLedgerAppendMode,
    EnumWorkLedgerAppendStatus,
    ModelWorkLedgerAppendReceipt,
    ModelWorkLedgerAppendRequest,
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
    def lane_rows(self, lanes: Sequence[str]) -> str:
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
