# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Append a commitment row to the ledger, once per request id."""

from __future__ import annotations

import sys
from pathlib import Path

from omnimarket.models.commitment import ModelCommitmentLedgerRequest
from omnimarket.nodes.node_commitment_writer_effect.models import (
    ModelCommitmentAppendRequest,
    ModelCommitmentAppendResult,
)
from omnimarket.nodes.node_commitment_writer_effect.protocols import (
    ProtocolCommitmentRowBuilder,
)
from omnimarket.nodes.node_reading_writer_effect.adapters.ledger_adapters import (
    stamp_request_cell,
)
from omnimarket.nodes.node_reading_writer_effect.protocols import (
    ProtocolReadingAppender,
)


class HandlerCommitmentAppend:
    """Build a commitment row and append it through the injected ledger appender."""

    def __init__(
        self,
        *,
        ledger: ProtocolCommitmentRowBuilder,
        appender: ProtocolReadingAppender | None,
    ) -> None:
        """``appender`` is None for the print-only command, which appends nothing."""
        self._ledger = ledger
        self._appender = appender

    def handle(
        self, request: ModelCommitmentAppendRequest
    ) -> ModelCommitmentAppendResult:
        built = self._ledger.handle(self._row_request(request))
        if built.row is None:
            return ModelCommitmentAppendResult(
                status="refused",
                refusals=built.refusals,
                exit_code=65,
                stderr="".join(
                    f"commitment: refused: {reason}\n" for reason in built.refusals
                ),
            )
        if self._appender is None:
            return ModelCommitmentAppendResult(
                status="built", row=built.row, stdout=f"{built.row}\n"
            )
        request_id = str(request.request_id)
        row = stamp_request_cell(built.row, request_id)
        outcome = self._appender.append(row + "\n", request_id)
        if outcome.status == "accepted":
            return ModelCommitmentAppendResult(
                status="accepted", row=row, stdout=f"{row}\n"
            )
        if outcome.status == "duplicate":
            return ModelCommitmentAppendResult(
                status="duplicate", stderr="commitment: already appended\n"
            )
        message = f"{outcome.status}: {outcome.message}"
        return ModelCommitmentAppendResult(
            status="not_appended",
            message=message,
            exit_code=1,
            stderr=f"commitment: not appended: {message}\n",
        )

    def _row_request(
        self, request: ModelCommitmentAppendRequest
    ) -> ModelCommitmentLedgerRequest:
        if request.withdraw is not None:
            return ModelCommitmentLedgerRequest(
                operation="build_withdraw_row",
                rules=request.rules,
                now=request.now,
                lane=request.lane,
                commitment_id=request.withdraw,
            )
        ask = request.ask
        if request.ask_file == "-":
            ask = sys.stdin.read()
        elif request.ask_file is not None:
            ask = Path(request.ask_file).read_text(encoding="utf-8")
        listed = (part.strip() for part in request.requires_csv.split(","))
        return ModelCommitmentLedgerRequest(
            operation="build_open_row",
            rules=request.rules,
            now=request.now,
            lane=request.lane,
            ask=ask.strip(),
            owner=request.owner,
            check=request.check,
            ticket=request.ticket,
            requires=request.requires + tuple(part for part in listed if part),
            due=request.due,
            nonce=request.request_id.hex[:8],
        )


__all__ = ["HandlerCommitmentAppend"]
