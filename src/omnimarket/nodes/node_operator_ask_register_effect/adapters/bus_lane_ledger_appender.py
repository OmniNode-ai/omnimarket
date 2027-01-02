# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The production ledger appender: the repository's bus append command, `onex work-ledger append` (OMN-27725)."""

from __future__ import annotations

import asyncio

from omnimarket.handlers.ledger_append_via_node import append_row_via_bus
from omnimarket.models.work_ledger_append import (
    EnumWorkLedgerAppendStatus,
    ModelWorkLedgerAppendReceipt,
    ModelWorkLedgerAppendRequest,
)

COMMAND_ENV = "ONEX_OPERATOR_ASK_LEDGER_COMMAND"


class CommandLedgerAppender:
    """Appends one request's rows through the bus append command; the ledger host dedupes on the request id."""

    async def append(
        self, request: ModelWorkLedgerAppendRequest, *, timeout_s: float
    ) -> ModelWorkLedgerAppendReceipt | None:
        ok, detail = await asyncio.to_thread(
            append_row_via_bus,
            request.rows.strip(),
            lane=request.requested_by_lane,
            request_id=request.request_id,
            command_env=COMMAND_ENV,
            timeout_s=int(timeout_s),
        )
        return ModelWorkLedgerAppendReceipt(
            request_id=request.request_id,
            status=EnumWorkLedgerAppendStatus.ACCEPTED
            if ok
            else EnumWorkLedgerAppendStatus.ERROR,
            exit_code=0 if ok else 1,
            message=detail[-2000:],
            ledger_lines=[],
            ledger_host="",
            duration_ms=0,
        )


__all__ = ["COMMAND_ENV", "CommandLedgerAppender"]
