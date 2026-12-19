# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Operator ask register (OMN-27725): one action per person-held row.

Pure: reads no file, runs no process, has no clock (the caller supplies ``now`` and the ledger rows).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Literal

from omnimarket.nodes.node_operator_ask_register_compute.models.model_operator_ask_register import (
    ModelOperatorAskAction,
    ModelOperatorAskRegisterRequest,
    ModelOperatorAskRegisterResult,
    ModelOperatorAskRow,
    ModelOperatorLedgerRow,
)

_STAMP = "%Y-%m-%dT%H:%M:%SZ"
OPERATOR = "operator"
ANSWER_TYPES = frozenset({"RULING", "OPERATOR-CONSENT"})


def _at(stamp: str) -> datetime:
    return datetime.strptime(stamp, _STAMP).replace(tzinfo=UTC)


def _fmt(moment: datetime) -> str:
    return moment.strftime(_STAMP)


def _is_ask(entry: ModelOperatorLedgerRow) -> bool:
    return entry.type == "MSG" and entry.to == OPERATOR and bool(entry.question)


def _matches_ask(
    entry: ModelOperatorLedgerRow,
    row: ModelOperatorAskRow,
    rows: list[ModelOperatorAskRow],
) -> bool:
    """An ask belongs to a row by last ask id, by row cell, or by the one row with its ticket."""
    if row.last_ask_id and entry.id == row.last_ask_id:
        return True
    if entry.row_id:
        return entry.row_id == row.row_id
    if row.last_ask_id or not row.ticket or entry.ticket != row.ticket:
        return False
    return sum(1 for other in rows if other.ticket == row.ticket) == 1


def _latest_ask(
    row: ModelOperatorAskRow,
    ledger: list[ModelOperatorLedgerRow],
    rows: list[ModelOperatorAskRow],
) -> ModelOperatorLedgerRow | None:
    asks = [e for e in ledger if _is_ask(e) and _matches_ask(e, row, rows)]
    return max(asks, key=lambda e: e.ts) if asks else None


def _question(row: ModelOperatorAskRow) -> str:
    return (
        f"Row {row.row_id} ({row.subject}) waits on you: "
        f"do you approve running `{row.command}`, or rule otherwise?"
    )


def _ask(
    row: ModelOperatorAskRow,
    now: datetime,
    hours: int,
    action: Literal["ASK", "RE_ASK"],
    age: int = 0,
) -> ModelOperatorAskAction:
    return ModelOperatorAskAction(
        row_id=row.row_id,
        action=action,
        addressee=OPERATOR,
        question=_question(row),
        command=row.command,
        ask_id=f"{_fmt(now)}-ask-{row.row_id}",
        asked_at=_fmt(now),
        due_at=_fmt(now + timedelta(hours=hours)),
        age_seconds=age,
    )


def _names_row(
    entry: ModelOperatorLedgerRow,
    row: ModelOperatorAskRow,
    now: datetime,
    after: datetime | None,
) -> bool:
    """An answer that names the row closes it whatever its ticket; only one after the ask counts."""
    return (
        entry.type in ANSWER_TYPES
        and row.row_id in entry.rows
        and _at(entry.ts) <= now
        and (after is None or _at(entry.ts) > after)
    )


def _named_answer(
    row: ModelOperatorAskRow,
    ledger: list[ModelOperatorLedgerRow],
    now: datetime,
    after: datetime | None,
) -> ModelOperatorLedgerRow | None:
    found = [e for e in ledger if _names_row(e, row, now, after)]
    return max(found, key=lambda e: e.ts) if found else None


def _named_action(
    row: ModelOperatorAskRow,
    entry: ModelOperatorLedgerRow,
    ask: ModelOperatorLedgerRow | None,
) -> ModelOperatorAskAction:
    if entry.parks:
        return _standing_action(row, entry)
    return ModelOperatorAskAction(
        row_id=row.row_id,
        action="CLOSE",
        cites=entry.ts,
        asked_at=ask.ts if ask else "",
        detail=f"{entry.type} {entry.ts} names row {row.row_id}",
    )


def _standing(
    row: ModelOperatorAskRow,
    ledger: list[ModelOperatorLedgerRow],
    before: datetime,
) -> ModelOperatorLedgerRow | None:
    found = [
        e
        for e in ledger
        if e.type in ANSWER_TYPES
        and row.ticket
        and e.ticket == row.ticket
        and _at(e.ts) <= before
    ]
    return max(found, key=lambda e: e.ts) if found else None


def _standing_action(
    row: ModelOperatorAskRow, ruling: ModelOperatorLedgerRow
) -> ModelOperatorAskAction:
    if ruling.parks:
        return ModelOperatorAskAction(
            row_id=row.row_id,
            action="PARKED",
            cites=ruling.ts,
            detail=f"{ruling.type} {ruling.ts}: {ruling.text}".strip(),
        )
    return ModelOperatorAskAction(
        row_id=row.row_id,
        action="DERIVED",
        cites=ruling.ts,
        detail=f"{ruling.type} {ruling.ts} answers it: {ruling.text}".strip(),
    )


class HandlerOperatorAskRegister:
    """Maps person-held rows and the ledger's ask and answer rows to one action per row."""

    def handle(
        self, request: ModelOperatorAskRegisterRequest
    ) -> ModelOperatorAskRegisterResult:
        now = _at(request.now)
        hours = request.reask_hours
        actions = [self._one(row, request, now, hours) for row in request.rows]
        return ModelOperatorAskRegisterResult(actions=actions)

    def _one(
        self,
        row: ModelOperatorAskRow,
        request: ModelOperatorAskRegisterRequest,
        now: datetime,
        hours: int,
    ) -> ModelOperatorAskAction:
        if row.step_done:
            return ModelOperatorAskAction(
                row_id=row.row_id, action="CLOSE", detail="the step is done"
            )
        if row.step in ("collaborator", "cloud_owner"):
            return ModelOperatorAskAction(
                row_id=row.row_id,
                action="ROUTE_OTHER",
                addressee=row.owner,
                command=row.command,
                question=f"Row {row.row_id} ({row.subject}) is your step: {row.command}",
            )
        if row.step in ("ticketing_write", "lab_doable"):
            return ModelOperatorAskAction(
                row_id=row.row_id,
                action="WORKER",
                command=row.command,
                detail="no person needed: place a line",
            )
        ledger = request.ledger
        ask = _latest_ask(row, ledger, request.rows)
        if ask is None:
            named = _named_answer(row, ledger, now, None)
            if named is not None:
                return _named_action(row, named, None)
            ruling = _standing(row, ledger, now)
            if ruling is not None:
                return _standing_action(row, ruling)
            return _ask(row, now, hours, "ASK")
        asked_at = _at(ask.ts)
        for entry in ledger:
            answered = (
                (entry.type == "ACK" and entry.re == ask.id)
                or (
                    entry.type in ANSWER_TYPES
                    and row.ticket
                    and entry.ticket == row.ticket
                    and _at(entry.ts) > asked_at
                )
                or _names_row(entry, row, now, asked_at)
            )
            if answered:
                return ModelOperatorAskAction(
                    row_id=row.row_id,
                    action="CLOSE",
                    cites=entry.ts,
                    asked_at=ask.ts,
                    detail=f"{entry.type} {entry.ts} answers ask {ask.id}",
                )
        ruling = _standing(row, ledger, asked_at)
        if ruling is not None:
            return _standing_action(row, ruling)
        due = asked_at + timedelta(hours=hours)
        age = int((now - asked_at).total_seconds())
        if now < due:
            return ModelOperatorAskAction(
                row_id=row.row_id,
                action="WAITING",
                addressee=OPERATOR,
                asked_at=ask.ts,
                due_at=_fmt(due),
                age_seconds=age,
                detail=f"asked {ask.id}; re-ask at {_fmt(due)}",
            )
        return _ask(row, now, hours, "RE_ASK", age)


__all__ = ["HandlerOperatorAskRegister"]
