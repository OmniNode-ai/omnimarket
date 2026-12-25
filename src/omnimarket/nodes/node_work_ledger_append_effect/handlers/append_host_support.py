# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-19609: what the append host needs beside its bus plumbing.

Waiting out a retry receipt for a mirrored row: nobody sends a mirrored row again, and the bus dead-letters a record after five
quick redeliveries, so a retry receipt (the fence, or a database that does not
answer) is waited out where the row is handled, with one log line for each time it is
asked again. Past the bound the retry receipt
is returned and the caller withholds the offset.

The append thread also counts the command's stage times here (OMN-20275).
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable

from omnimarket.handlers.work_ledger_append_thread import run_on_append_thread
from omnimarket.models.work_ledger_append import (
    EnumWorkLedgerAppendStatus,
    ModelWorkLedgerAppendReceipt,
    ModelWorkLedgerAppendRequest,
    ModelWorkLedgerTerminalRefused,
)
from omnimarket.nodes.node_work_ledger_append_effect.adapters.append_stage_times import (
    AppendStageTimes,
    recording,
)

logger = logging.getLogger("omnimarket.work_ledger_bus.bus")

WRITE_PATH_FAILURES = (
    EnumWorkLedgerAppendStatus.ERROR,
    EnumWorkLedgerAppendStatus.RETRY,
)


def handle_waiting_out_retry(
    handle: Callable[..., ModelWorkLedgerAppendReceipt],
    request: ModelWorkLedgerAppendRequest,
    writer_principal: str | None,
    wait_s: float,
    poll_s: float,
) -> ModelWorkLedgerAppendReceipt:
    """Handle ``request``; while the receipt is a retry, ask again every ``poll_s`` up to ``wait_s``."""
    receipt = handle(request, writer_principal=writer_principal)
    started = time.monotonic()
    deadline = started + wait_s
    asked = 1
    while (
        receipt.status == EnumWorkLedgerAppendStatus.RETRY
        and time.monotonic() < deadline
    ):
        logger.info(
            "work-ledger host: request %s got a retry receipt (attempt %d, %d ms waited): %s; "
            "asking again in %gs",
            request.request_id,
            asked,
            int((time.monotonic() - started) * 1000),
            receipt.message,
            poll_s,
        )
        time.sleep(poll_s)
        receipt = handle(request, writer_principal=writer_principal)
        asked += 1
    return receipt


async def handle_on_append_thread(
    handle: Callable[..., ModelWorkLedgerAppendReceipt],
    request: ModelWorkLedgerAppendRequest,
    writer_principal: str | None,
    wait_s: float,
    poll_s: float,
    times: AppendStageTimes,
) -> ModelWorkLedgerAppendReceipt:
    """Run ``handle_waiting_out_retry`` on the handler's one thread (OMN-27940), counting into ``times``."""

    def timed() -> ModelWorkLedgerAppendReceipt:
        with recording(times):
            return handle_waiting_out_retry(
                handle, request, writer_principal, wait_s, poll_s
            )

    return await run_on_append_thread(timed)


def error_receipt(
    request: ModelWorkLedgerAppendRequest, message: str, host: str
) -> ModelWorkLedgerAppendReceipt:
    return ModelWorkLedgerAppendReceipt(
        request_id=request.request_id,
        status=EnumWorkLedgerAppendStatus.ERROR,
        exit_code=70,
        message=message[-2000:],
        ledger_lines=[],
        ledger_host=host,
        duration_ms=0,
    )


def log_append_done(
    receipt: ModelWorkLedgerAppendReceipt, times: AppendStageTimes
) -> None:
    """One line per answered append, carrying stage names and numbers only (OMN-20275)."""
    logger.info(
        "work-ledger host %s request %s status=%s exit=%s lines=%s duration_ms=%s %s",
        receipt.ledger_host,
        receipt.request_id,
        receipt.status,
        receipt.exit_code,
        receipt.ledger_lines,
        receipt.duration_ms,
        times.describe(),
    )


def log_terminal_refused(refused: ModelWorkLedgerTerminalRefused) -> None:
    logger.error(
        "work-ledger host %s TERMINAL_REFUSED request %s lanes=%s tickets=%s "
        "prs=%s: %s; the CLAIMs these rows close stay open until their lease TTL",
        refused.ledger_host,
        refused.request_id,
        ",".join(refused.terminal_lanes) or "-",
        ",".join(refused.tickets) or "-",
        ",".join(refused.prs) or "-",
        refused.reason,
    )
