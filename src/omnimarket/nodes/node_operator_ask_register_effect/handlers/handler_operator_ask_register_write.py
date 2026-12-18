# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerOperatorAskRegisterWrite: appends the ledger MSG rows the ask register decides (OMN-27725).

Runs HandlerOperatorAskRegister unchanged, one row at a time, over a ledger from which the answer guard has
dropped the ticket cell of every RULING or OPERATOR-CONSENT row that cannot be told to answer one row
(two or more person-held rows share its ticket and its text names none of them). For each ASK and RE_ASK it
appends one MSG to=operator through the ledger's bus append, once per ask: the request id and the ask id come
from the row and the count of its earlier asks, so a resend or a stale ledger appends nothing twice.
"""

from __future__ import annotations

import logging
import re
import socket
from collections import Counter
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any
from uuid import NAMESPACE_URL, UUID, uuid5

from omnimarket.models.work_ledger_append import (
    EnumWorkLedgerAppendStatus,
    ModelWorkLedgerAppendRequest,
)
from omnimarket.nodes.node_operator_ask_register_compute.models.model_operator_ask_register import (
    ModelOperatorAskAction,
    ModelOperatorAskRegisterRequest,
    ModelOperatorAskRow,
    ModelOperatorLedgerRow,
)
from omnimarket.nodes.node_operator_ask_register_effect.models.model_operator_ask_write import (
    ModelOperatorAskWriteRequest,
    ModelOperatorAskWriteResult,
    ModelOperatorAskWriteRow,
)
from omnimarket.nodes.node_operator_ask_register_effect.protocols import (
    ProtocolOperatorAskDecider,
    ProtocolOperatorAskLedgerAppender,
)

if TYPE_CHECKING:
    from omnibase_core.container import ModelONEXContainer

logger = logging.getLogger(__name__)

OPERATOR = "operator"
ANSWER_TYPES = frozenset({"RULING", "OPERATOR-CONSENT"})
# A Protocol is the container's service key; it is never instantiated here.
APPENDER_PROTOCOL: type[Any] = ProtocolOperatorAskLedgerAppender
DECIDER_PROTOCOL: type[Any] = ProtocolOperatorAskDecider
_STAMP = "%Y-%m-%dT%H:%M:%SZ"
_TS = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
_FIELD = re.compile(r"^([A-Za-z][A-Za-z0-9_-]*)=(.*)$", re.DOTALL)
_ID_UNSAFE = re.compile(r"[^A-Za-z0-9._:/@+-]")
_ROW_TYPES = ("MSG", "ACK", *sorted(ANSWER_TYPES))


def parse_ledger_text(
    text: str, parking: frozenset[str]
) -> list[ModelOperatorLedgerRow]:
    """The ask, ACK, RULING and consent rows of ledger text; every other row is skipped."""
    found: list[ModelOperatorLedgerRow] = []
    for line in text.splitlines():
        parts = [p.strip() for p in line.split(" | ")]
        if len(parts) < 2 or not _TS.match(parts[0]) or parts[1] not in _ROW_TYPES:
            continue
        cells: dict[str, str] = {}
        prose: list[str] = []
        for part in parts[2:]:
            match = _FIELD.match(part)
            if match:
                cells[match.group(1)] = match.group(2)
            else:
                prose.append(part)
        if parts[1] == "MSG" and not (
            cells.get("to") == OPERATOR and cells.get("question")
        ):
            continue
        found.append(
            ModelOperatorLedgerRow.model_validate(
                {
                    "ts": parts[0],
                    "type": parts[1],
                    "id": cells.get("id", ""),
                    "ticket": cells.get("ticket", ""),
                    "to": cells.get("to", ""),
                    "re": cells.get("re", ""),
                    "row_id": cells.get("row_id", ""),
                    "question": cells.get("question", ""),
                    "text": " | ".join(prose),
                    "parks": parts[0] in parking and parts[1] in ANSWER_TYPES,
                }
            )
        )
    return found


def _names(entry: ModelOperatorLedgerRow, row_id: str) -> bool:
    pattern = rf"(?<![A-Za-z0-9]){re.escape(row_id)}(?![A-Za-z0-9])"
    return re.search(pattern, f"{entry.text} {entry.question}") is not None


def guard_answers(
    row: ModelOperatorAskRow,
    shared: frozenset[str],
    ledger: list[ModelOperatorLedgerRow],
) -> list[ModelOperatorLedgerRow]:
    """Drop the ticket cell of a ruling on a shared ticket that does not name this row."""
    if row.ticket not in shared:
        return ledger
    return [
        e.model_copy(update={"ticket": ""})
        if e.type in ANSWER_TYPES
        and e.ticket == row.ticket
        and not _names(e, row.row_id)
        else e
        for e in ledger
    ]


def _asks_of(
    row: ModelOperatorAskRow, ledger: list[ModelOperatorLedgerRow]
) -> list[ModelOperatorLedgerRow]:
    return [
        e
        for e in ledger
        if e.type == "MSG"
        and e.to == OPERATOR
        and e.question
        and (e.id == row.last_ask_id if row.last_ask_id else e.row_id == row.row_id)
    ]


def _cell(text: str) -> str:
    return " ".join(text.replace("|", "/").split())


def owner_cell(action: ModelOperatorAskAction, ask_id: str) -> str:
    """The owner-cell text of an action; every action reads a live owner."""
    if action.action in ("ASK", "RE_ASK", "WAITING"):
        return f"asked {ask_id} {action.asked_at} due {action.due_at}"
    if action.action == "PARKED":
        return f"parked by {action.cites}"
    if action.action == "DERIVED":
        return f"derived from {action.cites}"
    if action.action == "ROUTE_OTHER":
        return f"routed to {action.addressee}"
    if action.action == "WORKER":
        return "worker line"
    return f"closed by {action.cites or 'step done'}"


class HandlerOperatorAskRegisterWrite:
    """One ``ModelOperatorAskWriteRow`` per row; one ledger MSG per ASK and RE_ASK."""

    def __init__(self, container: ModelONEXContainer) -> None:
        self._container = container

    def _decide(
        self,
        request: ModelOperatorAskWriteRequest,
        decider: ProtocolOperatorAskDecider,
    ) -> list[tuple[ModelOperatorAskAction, str]]:
        ledger = parse_ledger_text(
            request.ledger_text, frozenset(request.parking_rulings)
        )
        tickets = Counter(r.ticket for r in request.rows if r.ticket)
        shared = frozenset(t for t, n in tickets.items() if n >= 2)
        decided: list[tuple[ModelOperatorAskAction, str]] = []
        for row in request.rows:
            visible = guard_answers(row, shared, ledger)
            result = decider.handle(
                ModelOperatorAskRegisterRequest(
                    now=request.now,
                    rows=[row],
                    ledger=visible,
                    reask_hours=request.reask_hours,
                )
            )
            action = result.actions[0]
            asks = _asks_of(row, visible)
            if action.action in ("ASK", "RE_ASK"):
                safe = _ID_UNSAFE.sub("-", row.row_id)
                ask_id = f"ask-{safe}-{len(asks) + 1}"
            else:
                ask_id = max(asks, key=lambda e: e.ts).id if asks else ""
            decided.append((action, ask_id))
        return decided

    def _message(
        self,
        request: ModelOperatorAskWriteRequest,
        row: ModelOperatorAskRow,
        action: ModelOperatorAskAction,
        ask_id: str,
        req: UUID,
    ) -> str:
        cells = [
            request.now,
            "MSG",
            f"lane={request.requested_by_lane}",
            f"to={OPERATOR}",
        ]
        if row.ticket:
            cells.append(f"ticket={_cell(row.ticket)}")
        cells += [
            f"row_id={_cell(row.row_id)}",
            f"id={ask_id}",
            f"question={_cell(action.question)}",
            f"asked_at={action.asked_at}",
            f"due_at={action.due_at}",
            f"req={req}",
            f"via=bus:{socket.gethostname().split('.', 1)[0]}",
            f"{action.action} for row {_cell(row.row_id)}, due {action.due_at}",
        ]
        return " | ".join(cells) + "\n"

    async def _write(
        self,
        request: ModelOperatorAskWriteRequest,
        row: ModelOperatorAskRow,
        action: ModelOperatorAskAction,
        ask_id: str,
    ) -> tuple[bool, str]:
        """Append one ask: whether it landed now, and the error text when it did not."""
        appender: ProtocolOperatorAskLedgerAppender = self._container.get_service(
            APPENDER_PROTOCOL
        )
        req = uuid5(NAMESPACE_URL, f"onex:operator-ask:{row.row_id}:{ask_id}")
        message = ModelWorkLedgerAppendRequest(
            request_id=req,
            rows=self._message(request, row, action, ask_id, req),
            requested_by_lane=request.requested_by_lane,
            requesting_host=socket.gethostname().split(".", 1)[0],
            requested_at=datetime.strptime(request.now, _STAMP).replace(tzinfo=UTC),
        )
        try:
            receipt = await appender.append(message, timeout_s=request.append_timeout_s)
        except (OSError, RuntimeError, ValueError) as exc:
            return False, f"{type(exc).__name__}: {exc}"
        if receipt is None:
            return False, f"no receipt within {request.append_timeout_s:.0f}s; resend"
        if receipt.status in (
            EnumWorkLedgerAppendStatus.REFUSED,
            EnumWorkLedgerAppendStatus.ERROR,
            EnumWorkLedgerAppendStatus.RETRY,
        ):
            return False, f"ledger {receipt.status.value}: {receipt.message}"
        return receipt.status == EnumWorkLedgerAppendStatus.ACCEPTED, ""

    async def handle(
        self, request: ModelOperatorAskWriteRequest
    ) -> ModelOperatorAskWriteResult:
        decider: ProtocolOperatorAskDecider = self._container.get_service(
            DECIDER_PROTOCOL
        )
        out: list[ModelOperatorAskWriteRow] = []
        errors: list[str] = []
        for row, (action, ask_id) in zip(
            request.rows, self._decide(request, decider), strict=True
        ):
            appended, error = False, ""
            cell = owner_cell(action, ask_id)
            if action.action in ("ASK", "RE_ASK"):
                appended, error = await self._write(request, row, action, ask_id)
                if error:
                    logger.warning("operator ask %s not written: %s", row.row_id, error)
                    errors.append(f"{row.row_id}: {error}")
                    cell = f"ask {ask_id} for {row.row_id} not yet written"
            out.append(
                ModelOperatorAskWriteRow(
                    row_id=row.row_id,
                    action=action.action,
                    owner_cell=cell,
                    ask_id=ask_id,
                    asked_at=action.asked_at,
                    due_at=action.due_at,
                    appended=appended,
                )
            )
        return ModelOperatorAskWriteResult(
            status="error" if errors else "ok",
            message="; ".join(errors)[-2000:],
            rows=out,
        )


__all__ = [
    "HandlerOperatorAskRegisterWrite",
    "guard_answers",
    "owner_cell",
    "parse_ledger_text",
]
