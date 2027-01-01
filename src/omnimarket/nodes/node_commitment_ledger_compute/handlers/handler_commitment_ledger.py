# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_commitment_ledger_compute: write an operator's ask as a commitment row, fold commitment rows, list what is owed.

Definition-B: ``handle(ModelCommitmentLedgerRequest) -> ModelCommitmentLedgerResult``. Pure: the clock reading, the rules
and the ledger rows come in on the request. A commitment's due time is a ``due=`` cell on its opening row, and
``successor_list`` reads every unfinished commitment from the rows, so a hand-over is not a copied free-text list.
"""

from __future__ import annotations

from datetime import UTC, datetime

from omnimarket.handlers import ledger_row_grammar as grammar
from omnimarket.handlers.commitment_rows import (
    encode_ask,
    fold_commitments,
    open_row,
    open_row_refusals,
    withdraw_row,
    withdraw_row_refusals,
)
from omnimarket.models.commitment import (
    EnumCommitmentStatus,
    ModelCommitment,
    ModelCommitmentLedgerRequest,
    ModelCommitmentLedgerResult,
)
from omnimarket.models.model_reading import ModelLedgerEvidenceRow

_DUE_CELL = "due"
_STAMP_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
_UNFINISHED = (EnumCommitmentStatus.OPEN, EnumCommitmentStatus.REGRESSED)


def _stamp(text: str) -> datetime | None:
    """A UTC ledger stamp, or None when the text is not one."""
    try:
        return datetime.strptime(text, _STAMP_FORMAT).replace(tzinfo=UTC)
    except ValueError:
        return None


class HandlerCommitmentLedger:
    """Build the row that records an ask, or fold ledger rows into the commitments they declare."""

    def handle(
        self, request: ModelCommitmentLedgerRequest
    ) -> ModelCommitmentLedgerResult:
        if request.operation == "build_open_row":
            return self._open(request)
        if request.operation == "build_withdraw_row":
            refusals = withdraw_row_refusals(request.lane, request.commitment_id)
            if refusals:
                return ModelCommitmentLedgerResult(
                    operation=request.operation, refusals=tuple(refusals)
                )
            return ModelCommitmentLedgerResult(
                operation=request.operation,
                row=withdraw_row(
                    request.rules, request.now, request.lane, request.commitment_id
                ),
            )
        rows = request.ledger_rows + self._rows_of_lines(request)
        commitments, malformed = self._fold_with_due(rows, request)
        if request.operation == "fold":
            return ModelCommitmentLedgerResult(
                operation=request.operation,
                commitments=tuple(commitments),
                malformed=tuple(malformed),
            )
        # successor_list: dated commitments by due time, then the undated ones by age.
        owed = sorted(
            (c for c in commitments if c.status in _UNFINISHED),
            key=lambda c: (c.due is None, c.due or c.opened_at, c.commitment_id),
        )
        overdue = tuple(
            c.commitment_id for c in owed if c.due is not None and c.due <= request.now
        )
        return ModelCommitmentLedgerResult(
            operation=request.operation,
            commitments=tuple(owed),
            overdue=overdue,
            successor_lines=tuple(
                self._line(c, c.commitment_id in overdue) for c in owed
            ),
            malformed=tuple(malformed),
        )

    def _open(
        self, request: ModelCommitmentLedgerRequest
    ) -> ModelCommitmentLedgerResult:
        refusals = open_row_refusals(
            request.rules,
            request.lane,
            request.ask,
            request.owner,
            request.check,
            request.requires,
            request.nonce,
        )
        if request.due and _stamp(request.due) is None:
            refusals.append(
                f"{_DUE_CELL}={request.due!r} is not a UTC stamp like 2026-01-31T17:00:00Z"
            )
        if refusals:
            return ModelCommitmentLedgerResult(
                operation=request.operation, refusals=tuple(refusals)
            )
        row = open_row(
            request.rules,
            request.now,
            request.lane,
            request.ask,
            request.owner,
            request.check,
            request.ticket,
            request.requires,
            request.nonce,
        )
        if request.due:
            # Before the check cell: the ask stays the row's last cell.
            row = row.replace(" | check=", f" | {_DUE_CELL}={request.due} | check=", 1)
        return ModelCommitmentLedgerResult(operation=request.operation, row=row)

    def _rows_of_lines(
        self, request: ModelCommitmentLedgerRequest
    ) -> tuple[ModelLedgerEvidenceRow, ...]:
        """The request's raw ledger lines of the commitment row type; any other line is not a row here."""
        types = frozenset({request.rules.row_type})
        rows: list[ModelLedgerEvidenceRow] = []
        for line in request.ledger_lines:
            parsed = grammar.parse_row(line, types=types)
            stamp = _stamp(parsed.stamp) if parsed is not None else None
            if parsed is None or stamp is None:
                continue
            cells = {k: v[0] for k, v in parsed.fields.items() if v and v[0]}
            rows.append(
                ModelLedgerEvidenceRow(
                    stamp=stamp,
                    row_type=parsed.row_type,
                    lane=cells.get("lane"),
                    cells=cells,
                    raw=line.rstrip("\n"),
                )
            )
        return tuple(rows)

    def _line(self, commitment: ModelCommitment, overdue: bool) -> str:
        due = commitment.due.strftime(_STAMP_FORMAT) if commitment.due else "none"
        return (
            f"{commitment.commitment_id} due={due} "
            f"overdue={'yes' if overdue else 'no'} status={commitment.status.value} "
            f"owner={commitment.owner} ticket={commitment.ticket or 'none'} "
            f'ask="{encode_ask(commitment.ask)}"'
        )

    def _fold_with_due(
        self,
        rows: tuple[ModelLedgerEvidenceRow, ...],
        request: ModelCommitmentLedgerRequest,
    ) -> tuple[list[ModelCommitment], list[str]]:
        """The folded commitments with their due times. An unreadable due keeps the commitment and is named."""
        commitments, malformed = fold_commitments(rows, request.rules)
        cells = {
            row.cells.get("commitment", ""): row.cells[_DUE_CELL]
            for row in rows
            if row.row_type == request.rules.row_type
            and row.cells.get(request.rules.kind_cell) == request.rules.kind_value
            and _DUE_CELL in row.cells
        }
        dated: list[ModelCommitment] = []
        for commitment in commitments:
            text = cells.get(commitment.commitment_id)
            due = _stamp(text) if text else None
            if text and due is None:
                malformed.append(
                    f"{commitment.commitment_id}: unreadable {_DUE_CELL}={text}"
                )
            dated.append(commitment.model_copy(update={"due": due}))
        return dated, malformed


__all__ = ["HandlerCommitmentLedger"]
