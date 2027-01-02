# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Append a commitment row to the ledger, once per request id."""

from __future__ import annotations

from datetime import UTC, datetime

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
        appender: ProtocolReadingAppender,
    ) -> None:
        self._ledger = ledger
        self._appender = appender

    def handle(
        self, request: ModelCommitmentAppendRequest
    ) -> ModelCommitmentAppendResult:
        built = self._ledger.handle(
            ModelCommitmentLedgerRequest(
                operation="build_open_row",
                rules=request.rules,
                now=datetime.now(UTC),
                lane=request.lane,
                ask=request.ask.strip(),
                owner=request.owner,
                check=request.check,
                ticket=request.ticket,
                requires=request.requires,
                due=request.due,
                nonce=request.request_id.hex[:8],
            )
        )
        if built.row is None:
            return ModelCommitmentAppendResult(
                status="refused", refusals=built.refusals
            )
        request_id = str(request.request_id)
        row = stamp_request_cell(built.row, request_id)
        outcome = self._appender.append(row + "\n", request_id)
        if outcome.status == "accepted":
            return ModelCommitmentAppendResult(status="accepted", row=row)
        if outcome.status == "duplicate":
            return ModelCommitmentAppendResult(status="duplicate")
        return ModelCommitmentAppendResult(
            status="not_appended", message=f"{outcome.status}: {outcome.message}"
        )


__all__ = ["HandlerCommitmentAppend"]
