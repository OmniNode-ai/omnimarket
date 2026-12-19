# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerMacStepSurface: record a typed Mac step, surface each open step once (OMN-27737).

``handle(request: ModelMacStepSurfaceRequest) -> ModelMacStepSurfaceResult``.

``record_step`` refuses a step with no reason or a reason outside the closed list, and otherwise writes the
``kind=mac-step`` STATUS row through the lab-fill Mac-step writer, whose request id derives from the step id
alone, so a resend answers duplicate. ``surface_open`` reads the open steps from the given ledger rows with
the Mac-step judge (never copied) and appends one MSG to the orchestrator per open step that no earlier
surfacing MSG already names, so a second run over the same rows, or over rows that now hold the MSG,
appends nothing. A step a CLAIM ``item=mac-step:<id>`` took and a TERMINAL closed is never open.
"""

from __future__ import annotations

import asyncio
import socket
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from omnimarket.models.lab_fill_mac_step import (
    ModelLabFillMacStepRequest,
)
from omnimarket.models.mac_step.model_mac_step import ModelMacStepRequest
from omnimarket.models.work_ledger_append import (
    EnumWorkLedgerAppendStatus,
    ModelWorkLedgerAppendReceipt,
    ModelWorkLedgerAppendRequest,
)
from omnimarket.nodes.node_mac_step_surface_effect.handlers.helpers_lab_fill_effect import (
    iso_utc,
    request_id,
    stamp_row,
)
from omnimarket.nodes.node_mac_step_surface_effect.handlers.helpers_lab_fill_mac_step import (
    record_mac_step,
)
from omnimarket.nodes.node_mac_step_surface_effect.protocols.protocol_lab_fill_ports import (
    ProtocolLabFillClock,
    ProtocolLabFillStatusAppender,
)

from ..models.model_mac_step_surface import (
    MAC_STEP_REASONS,
    ModelMacStepSurfaceRequest,
    ModelMacStepSurfaceResult,
)
from ..protocols import ProtocolMacStepJudge, ProtocolMacStepRunHandler

if TYPE_CHECKING:
    from omnibase_core.container import ModelONEXContainer

__all__: list[str] = ["HandlerMacStepSurface"]

_SURFACE_KIND = "mac-step-surface"
_MAX_OPEN = 10_000
_KEY_ProtocolLabFillStatusAppender: type[Any] = ProtocolLabFillStatusAppender
_KEY_ProtocolLabFillClock: type[Any] = ProtocolLabFillClock
_KEY_ProtocolMacStepJudge: type[Any] = ProtocolMacStepJudge
_KEY_ProtocolMacStepRunHandler: type[Any] = ProtocolMacStepRunHandler


def _cell(value: str) -> str:
    return " ".join(value.replace("|", "/").split())


def _already_surfaced(lines: tuple[str, ...]) -> set[str]:
    """Step ids a surfacing MSG in these rows already names."""
    done: set[str] = set()
    for line in lines:
        cells = [c.strip() for c in line.split("|")]
        if len(cells) < 2 or cells[1] != "MSG":
            continue
        if f"kind={_SURFACE_KIND}" not in cells:
            continue
        done.update(c.removeprefix("step=") for c in cells if c.startswith("step="))
    return done


class HandlerMacStepSurface:
    """Write and surface typed Mac steps through an injected ledger appender."""

    def __init__(self, container: ModelONEXContainer) -> None:
        self._container = container

    def _appender(self) -> ProtocolLabFillStatusAppender:
        service: ProtocolLabFillStatusAppender = self._container.get_service(
            _KEY_ProtocolLabFillStatusAppender
        )
        return service

    def _clock(self) -> ProtocolLabFillClock:
        service: ProtocolLabFillClock = self._container.get_service(
            _KEY_ProtocolLabFillClock
        )
        return service

    def _judge(self) -> ProtocolMacStepJudge:
        service: ProtocolMacStepJudge = self._container.get_service(
            _KEY_ProtocolMacStepJudge
        )
        return service

    def handle(self, request: ModelMacStepSurfaceRequest) -> ModelMacStepSurfaceResult:
        if request.operation == "record_step":
            return self._record(request)
        if request.operation == "run_open":
            run_pass: ProtocolMacStepRunHandler = self._container.get_service(
                _KEY_ProtocolMacStepRunHandler
            )
            return run_pass.handle(request)
        return self._surface(request)

    def _record(self, request: ModelMacStepSurfaceRequest) -> ModelMacStepSurfaceResult:
        problems = []
        if not request.reason:
            problems.append("reason is missing")
        elif request.reason not in MAC_STEP_REASONS:
            problems.append(
                f"reason {request.reason!r} is not one of {', '.join(MAC_STEP_REASONS)}"
            )
        if not request.step_id:
            problems.append("step_id is missing")
        if not request.ticket:
            problems.append("ticket is missing")
        if not request.brief.strip():
            problems.append("brief is missing")
        if problems:
            return ModelMacStepSurfaceResult(
                outcome="refused", message="; ".join(problems)
            )
        written = record_mac_step(
            ModelLabFillMacStepRequest(
                step_id=request.step_id,
                lane=request.lane or request.surfacing_lane,
                ticket=request.ticket,
                repo=request.repo,
                terms=(request.reason,),
                brief=request.brief,
                command=request.command,
                ledger_id=request.ledger_id,
                requested_by_lane=request.surfacing_lane,
            ),
            self._appender(),
            self._clock(),
            timeout_s=request.timeout_s,
        )
        return ModelMacStepSurfaceResult(
            outcome=written.outcome if written.outcome != "no-appender" else "error",
            rows=(written.row,) if written.outcome == "appended" else (),
            message=written.message,
        )

    def _surface(
        self, request: ModelMacStepSurfaceRequest
    ) -> ModelMacStepSurfaceResult:
        clock = self._clock()
        appender = self._appender()
        now = request.now or iso_utc(clock.now_epoch_s())
        open_result = self._judge().handle(
            ModelMacStepRequest(
                ledger_lines=request.ledger_lines, now=now, limit=_MAX_OPEN
            )
        )
        known = _already_surfaced(request.ledger_lines)
        todo = [s for s in open_result.open_steps if s.step_id not in known]
        if not todo:
            return ModelMacStepSurfaceResult(outcome="none-open")
        host = socket.gethostname().split(".", 1)[0]
        sent: list[str] = []
        ids: list[str] = []
        failures: list[str] = []
        for step in todo[: request.limit]:
            req = request_id(_SURFACE_KIND, step.step_id)
            brief = _cell(step.lane_brief)
            text = f"Mac step {step.step_id} is open: {brief}"
            plain = " | ".join(
                [
                    now,
                    "MSG",
                    f"from={request.surfacing_lane}",
                    f"to={request.orchestrator_lane}",
                    f"id={now}-{request.surfacing_lane}-{step.step_id}",
                    f"ticket={step.ticket}" if step.ticket else "ticket=none",
                    f"kind={_SURFACE_KIND}",
                    f"step={step.step_id}",
                    text,
                ]
            )
            message = ModelWorkLedgerAppendRequest(
                request_id=req,
                ledger_id=request.ledger_id,
                rows=stamp_row(plain, req, host) + "\n",
                requested_by_lane=request.surfacing_lane,
                requesting_host=host,
                requested_at=datetime.fromtimestamp(clock.now_epoch_s(), UTC),
            )
            try:
                receipt = _run(appender, message, request.timeout_s)
            except (OSError, RuntimeError, ValueError) as exc:
                failures.append(f"{step.step_id}: {type(exc).__name__}: {exc}")
                continue
            if receipt is None:
                failures.append(f"{step.step_id}: no receipt")
            elif receipt.status == EnumWorkLedgerAppendStatus.ACCEPTED:
                sent.append(plain)
                ids.append(step.step_id)
            elif receipt.status != EnumWorkLedgerAppendStatus.DUPLICATE:
                failures.append(f"{step.step_id}: {receipt.status.value}")
        return ModelMacStepSurfaceResult(
            outcome="error"
            if failures and not sent
            else "surfaced"
            if sent
            else "none-open",
            surfaced_step_ids=tuple(ids),
            rows=tuple(sent),
            message="; ".join(failures)[:2000],
        )


def _run(
    appender: ProtocolLabFillStatusAppender,
    message: ModelWorkLedgerAppendRequest,
    timeout_s: float,
) -> ModelWorkLedgerAppendReceipt | None:
    """Await one append from a synchronous caller, inside a running loop or not."""

    async def _await() -> ModelWorkLedgerAppendReceipt | None:
        return await appender.append(message, timeout_s=timeout_s)

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(_await())
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, _await()).result()
