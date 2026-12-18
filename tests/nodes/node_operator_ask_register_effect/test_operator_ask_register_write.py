# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27725: the effect that writes the operator ask rows (AC1 to AC4 at the writer seam)."""

from __future__ import annotations

import asyncio
from typing import Any
from uuid import UUID

import pytest
from omnibase_core.container import ModelONEXContainer

from omnimarket.models.work_ledger_append import (
    EnumWorkLedgerAppendStatus,
    ModelWorkLedgerAppendReceipt,
    ModelWorkLedgerAppendRequest,
)
from omnimarket.nodes.node_operator_ask_register_compute.handlers.handler_operator_ask_register import (
    HandlerOperatorAskRegister,
)
from omnimarket.nodes.node_operator_ask_register_effect.handlers.handler_operator_ask_register_write import (
    APPENDER_PROTOCOL,
    DECIDER_PROTOCOL,
    HandlerOperatorAskRegisterWrite,
)
from omnimarket.nodes.node_operator_ask_register_effect.models.model_operator_ask_write import (
    ModelOperatorAskWriteRequest,
    ModelOperatorAskWriteResult,
)

pytestmark = pytest.mark.unit

T0 = "2026-12-16T22:54:00Z"


class FakeAppender:
    """Records appended rows; answers duplicate for a request id it has seen."""

    def __init__(self) -> None:
        self.seen: set[UUID] = set()
        self.requests: list[ModelWorkLedgerAppendRequest] = []
        self.text = ""

    async def append(
        self, request: ModelWorkLedgerAppendRequest, *, timeout_s: float
    ) -> ModelWorkLedgerAppendReceipt | None:
        self.requests.append(request)
        duplicate = request.request_id in self.seen
        self.seen.add(request.request_id)
        if not duplicate:
            self.text += request.rows
        return ModelWorkLedgerAppendReceipt(
            request_id=request.request_id,
            status=EnumWorkLedgerAppendStatus.DUPLICATE
            if duplicate
            else EnumWorkLedgerAppendStatus.ACCEPTED,
            exit_code=0,
            message="",
            ledger_lines=[1],
            ledger_host="h",
            duration_ms=1,
        )


def _row(row_id: str, **over: object) -> dict[str, object]:
    base: dict[str, object] = {
        "row_id": row_id,
        "kind": "person-held",
        "subject": f"subject of {row_id}",
        "ticket": f"T-{row_id}",
        "step": "operator",
        "command": f"do-{row_id} --now",
    }
    base.update(over)
    return base


def _run(
    fake: FakeAppender,
    rows: list[dict[str, object]],
    ledger_text: str = "",
    now: str = T0,
    **extra: Any,
) -> ModelOperatorAskWriteResult:
    request = ModelOperatorAskWriteRequest.model_validate(
        {"now": now, "rows": rows, "ledger_text": ledger_text, **extra}
    )
    return asyncio.run(_handle(fake, request))


async def _handle(
    appender: Any, request: ModelOperatorAskWriteRequest
) -> ModelOperatorAskWriteResult:
    container = ModelONEXContainer()
    registry = container.service_registry
    await registry.register_instance(DECIDER_PROTOCOL, HandlerOperatorAskRegister())
    await registry.register_instance(APPENDER_PROTOCOL, appender)
    return await HandlerOperatorAskRegisterWrite(container).handle(request)


def _by_row(result: ModelOperatorAskWriteResult) -> dict[str, Any]:
    return {r.row_id: r for r in result.rows}


def test_operator_ask_first_ask_is_dated() -> None:
    fake = FakeAppender()
    result = _run(fake, [_row("A28")])
    only = result.rows[0]
    assert only.action == "ASK"
    assert only.appended is True
    assert only.owner_cell == f"asked {only.ask_id} {T0} due 2026-12-17T22:54:00Z"
    lines = fake.text.strip().splitlines()
    assert len(lines) == 1
    cells = lines[0].split(" | ")
    assert cells[1] == "MSG"
    for cell in (
        "to=operator",
        "row_id=A28",
        f"id={only.ask_id}",
        f"asked_at={T0}",
        "due_at=2026-12-17T22:54:00Z",
    ):
        assert cell in cells
    assert any(c.startswith("question=") and "do-A28 --now" in c for c in cells)


def test_operator_ask_reask_interval() -> None:
    fake = FakeAppender()
    first = _run(fake, [_row("A28")])
    ask_id = first.rows[0].ask_id
    appended = len(fake.requests)
    again = _run(fake, [_row("A28")], fake.text, now="2026-12-17T10:00:00Z")
    assert again.rows[0].action == "WAITING"
    assert again.rows[0].appended is False
    assert len(fake.requests) == appended
    assert again.rows[0].owner_cell == f"asked {ask_id} {T0} due 2026-12-17T22:54:00Z"
    late = _run(fake, [_row("A28")], fake.text, now="2026-12-17T23:54:00Z")
    assert late.rows[0].action == "RE_ASK"
    assert late.rows[0].appended is True
    assert len(fake.requests) == appended + 1
    same_window = _run(fake, [_row("A28")], fake.text, now="2026-12-18T00:30:00Z")
    assert same_window.rows[0].action == "WAITING"
    assert len(fake.requests) == appended + 1


def test_operator_ask_same_window_stale_ledger_appends_nothing_twice() -> None:
    fake = FakeAppender()
    _run(fake, [_row("A28")])
    stale = _run(fake, [_row("A28")], "")
    assert fake.text.count("| MSG |") == 1
    assert stale.rows[0].appended is False


def test_operator_ask_answer_closes_or_derives() -> None:
    fake = FakeAppender()
    ruling = "2026-12-01T10:00:00Z | RULING | ticket=T-A1 | go ahead"
    derived = _run(fake, [_row("A1")], ruling)
    assert derived.rows[0].action == "DERIVED"
    assert derived.rows[0].owner_cell == "derived from 2026-12-01T10:00:00Z"
    assert fake.text == ""
    parked = _run(fake, [_row("A1")], ruling, parking_rulings=["2026-12-01T10:00:00Z"])
    assert parked.rows[0].owner_cell == "parked by 2026-12-01T10:00:00Z"
    first = _run(fake, [_row("A2")])
    ack = f"2026-12-16T23:30:00Z | ACK | re={first.rows[0].ask_id} | done"
    closed = _run(
        fake, [_row("A2")], fake.text + ack + "\n", now="2026-12-16T23:40:00Z"
    )
    assert closed.rows[0].action == "CLOSE"
    assert closed.rows[0].owner_cell == "closed by 2026-12-16T23:30:00Z"
    assert fake.text.count("| MSG |") == 1


def test_operator_ask_routes_non_operator_rows() -> None:
    fake = FakeAppender()
    result = _run(
        fake,
        [
            _row("A79", step="collaborator", owner="jake"),
            _row("A8", step="lab_doable"),
            _row("A154", step="ticketing_write"),
        ],
    )
    cells = {r.row_id: r.owner_cell for r in result.rows}
    assert cells == {
        "A79": "routed to jake",
        "A8": "worker line",
        "A154": "worker line",
    }
    assert fake.requests == []
    assert "to=operator" not in fake.text


def test_operator_ask_shared_ticket_ruling_does_not_answer() -> None:
    fake = FakeAppender()
    rows = [_row("A1", ticket="T-X"), _row("A2", ticket="T-X")]
    ruling = "2026-12-01T10:00:00Z | RULING | ticket=T-X | a general ruling"
    result = _run(fake, rows, ruling)
    assert [r.action for r in result.rows] == ["ASK", "ASK"]
    named = "2026-12-01T10:00:00Z | RULING | ticket=T-X | go ahead on A1 only"
    result = _run(FakeAppender(), rows, named)
    assert _by_row(result)["A1"].action == "DERIVED"
    assert _by_row(result)["A2"].action == "ASK"
    alone = _run(
        FakeAppender(), [_row("A3", ticket="T-Y")], ruling.replace("T-X", "T-Y")
    )
    assert alone.rows[0].action == "DERIVED"


def test_operator_ask_owner_cell_never_says_no_live_owner() -> None:
    fake = FakeAppender()
    rows = [
        _row("A1"),
        _row("A2", step="collaborator", owner="jake"),
        _row("A3", step="lab_doable"),
        _row("A4", step_done=True),
        _row("A5", ticket="T-R"),
    ]
    ledger = "2026-12-01T10:00:00Z | RULING | ticket=T-R | ok"
    result = _run(fake, rows, ledger)
    assert len(result.rows) == len(rows)
    for r in result.rows:
        assert r.owner_cell
        assert "no live owner" not in r.owner_cell


class FailingAppender:
    async def append(
        self, request: ModelWorkLedgerAppendRequest, *, timeout_s: float
    ) -> ModelWorkLedgerAppendReceipt | None:
        raise RuntimeError("bus down")


def test_operator_ask_failed_append_reports_error_not_silence() -> None:
    result = _run(FailingAppender(), [_row("A1")])  # type: ignore[arg-type]
    assert result.rows[0].appended is False
    assert result.status == "error"
    assert "bus down" in result.message
    assert "no live owner" not in result.rows[0].owner_cell
