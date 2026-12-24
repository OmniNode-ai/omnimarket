# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Mac step: write the typed STATUS row for a brief the send gate refused as Mac-bound (OMN-19998).

A refused Mac step used to stay free text, so nothing read it. This writes one STATUS row,
``kind=mac-step``, per queue id through the node's ledger appender, under a request id derived
from that id alone: a resend answers duplicate and never appends twice. The open-step reader is
``node_mac_step_compute``; the row's free text is the step text it hands to a workflow lane.
"""

from __future__ import annotations

import asyncio
import hashlib
import socket
from collections.abc import Awaitable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime

from omnimarket.handlers.bus_binding.outbox import CLASH_MARK
from omnimarket.models.lab_fill_mac_step import (
    ModelLabFillMacStepRequest,
    ModelLabFillMacStepResult,
)
from omnimarket.models.work_ledger_append import (
    EnumWorkLedgerAppendStatus,
    ModelWorkLedgerAppendReceipt,
    ModelWorkLedgerAppendRequest,
)

from ..protocols import ProtocolLabFillClock, ProtocolLabFillStatusAppender
from .helpers_lab_fill_effect import (
    FIELD,
    iso_utc,
    request_id,
    stamp_row,
)

_TEXT_LIMIT = 500
_OUTCOMES = {
    EnumWorkLedgerAppendStatus.ACCEPTED: "appended",
    EnumWorkLedgerAppendStatus.DUPLICATE: "duplicate",
    EnumWorkLedgerAppendStatus.REFUSED: "refused",
    EnumWorkLedgerAppendStatus.ERROR: "error",
}


class UnwiredLedgerAppender:
    """The appender of a node whose deployment declares none: every append says so and writes nothing."""

    async def append(
        self, request: ModelWorkLedgerAppendRequest, *, timeout_s: float
    ) -> ModelWorkLedgerAppendReceipt | None:
        raise RuntimeError(
            "no ledger appender is wired: set ONEX_LAB_FILL_LEDGER_BUS_LANE and OMNIBASE_PATH"
        )


UNWIRED_LEDGER_APPENDER = UnwiredLedgerAppender()


def appender_or_unwired() -> ProtocolLabFillStatusAppender:
    """The bus appender the deployment declares, else the unwired one."""
    from ..protocols.local_lab_fill_adapters import appender_from_environment

    return appender_from_environment() or UNWIRED_LEDGER_APPENDER


def _cell(value: str) -> str:
    """One ledger cell: no pipe, no line break, no run of blanks."""
    return " ".join(value.replace("|", "/").split())


def step_text(brief: str) -> str:
    """The step as the brief states it: its ``TASK:`` line, else its first line that is not a heading."""
    lines = [ln.strip() for ln in brief.splitlines() if ln.strip()]
    task = next((ln for ln in lines if ln.startswith("TASK:")), "")
    chosen = task or next((ln for ln in lines if not ln.startswith("#")), "")
    text = _cell(chosen)[:_TEXT_LIMIT]
    # A last cell that reads key=value would be taken for a field, not for the text.
    return f"step: {text}" if FIELD.match(text) else text


def _run(
    awaitable: Awaitable[ModelWorkLedgerAppendReceipt | None],
) -> ModelWorkLedgerAppendReceipt | None:
    """Run an append to its end from a synchronous caller, inside a running loop or not."""

    async def _await() -> ModelWorkLedgerAppendReceipt | None:
        return await awaitable

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(_await())
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, _await()).result()


def record_mac_step(
    request: ModelLabFillMacStepRequest,
    appender: ProtocolLabFillStatusAppender,
    clock: ProtocolLabFillClock,
    *,
    timeout_s: float,
) -> ModelLabFillMacStepResult:
    """Append the one mac-step row of a refused queue id; a failed append is reported, never raised."""
    host = socket.gethostname().split(".", 1)[0]
    req = request_id("mac-step", request.step_id)
    sha = hashlib.sha256(request.brief.encode("utf-8")).hexdigest()[:12]
    cells = [
        "STATUS",
        f"lane={request.lane}",
        f"ticket={request.ticket}",
        "kind=mac-step",
        f"step={request.step_id}",
    ]
    if request.repo:
        cells.append(f"repo={request.repo}")
    if request.terms:
        cells.append(
            "terms=" + ",".join(_cell(t).replace(",", ";") for t in request.terms)
        )
    if request.command:
        cells.append(f"command={_cell(request.command)}")
    cells += [f"brief-sha={sha}", step_text(request.brief)]
    plain = f"{iso_utc(clock.now_epoch_s())} | " + " | ".join(cells)
    message = ModelWorkLedgerAppendRequest(
        request_id=req,
        ledger_id=request.ledger_id,
        rows=stamp_row(plain, req, host) + "\n",
        requested_by_lane=request.requested_by_lane,
        requesting_host=host,
        requested_at=datetime.fromtimestamp(clock.now_epoch_s(), UTC),
    )
    try:
        receipt = _run(appender.append(message, timeout_s=timeout_s))
    except (OSError, RuntimeError, ValueError) as exc:
        return ModelLabFillMacStepResult(
            outcome="error", row=plain, message=f"{type(exc).__name__}: {exc}"[:2000]
        )
    if receipt is None:
        return ModelLabFillMacStepResult(
            outcome="error",
            row=plain,
            message=f"no receipt within {timeout_s:.0f}s; resend under the same request id",
        )
    outcome = _OUTCOMES[receipt.status]
    # A resend carries a later timestamp, so the ledger refuses the step's request id as other rows: the step is there.
    if receipt.status is EnumWorkLedgerAppendStatus.REFUSED and (
        CLASH_MARK in receipt.message
    ):
        outcome = "duplicate"
    return ModelLabFillMacStepResult(
        outcome=outcome, row=plain, message=receipt.message
    )
