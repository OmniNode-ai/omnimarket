# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The Mac-step surface node: a typed step with a reason, and each open step surfaced once (OMN-27737)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

import pytest
from omnibase_core.container import ModelONEXContainer

from omnimarket.handlers.bus_binding.outbox import CLASH_MARK
from omnimarket.handlers.ledger_row_grammar import _id_refusal, parse_row
from omnimarket.models.work_ledger_append import (
    EnumWorkLedgerAppendStatus,
    ModelWorkLedgerAppendReceipt,
    ModelWorkLedgerAppendRequest,
)
from omnimarket.nodes.node_lab_fill_effect.protocols import (
    ProtocolLabFillClock,
    ProtocolLabFillStatusAppender,
)
from omnimarket.nodes.node_mac_step_compute.handlers.handler_mac_step import (
    HandlerMacStep,
)
from omnimarket.nodes.node_mac_step_surface_effect.handlers.handler_mac_step_surface import (
    HandlerMacStepSurface,
)
from omnimarket.nodes.node_mac_step_surface_effect.models.model_mac_step_surface import (
    MAC_STEP_REASONS,
    ModelMacStepSurfaceRequest,
)
from omnimarket.nodes.node_mac_step_surface_effect.protocols import (
    ProtocolMacStepJudge,
)

pytestmark = pytest.mark.unit

NOW = "2026-12-17T05:00:00Z"
START = 1_797_483_600.0


@dataclass
class _Appender:
    sent: list[ModelWorkLedgerAppendRequest] = field(default_factory=list)
    _seen: set[str] = field(default_factory=set)

    async def append(
        self, request: ModelWorkLedgerAppendRequest, *, timeout_s: float
    ) -> ModelWorkLedgerAppendReceipt | None:
        self.sent.append(request)
        rid = str(request.request_id)
        status = (
            EnumWorkLedgerAppendStatus.DUPLICATE
            if rid in self._seen
            else EnumWorkLedgerAppendStatus.ACCEPTED
        )
        self._seen.add(rid)
        return ModelWorkLedgerAppendReceipt(
            request_id=UUID(rid),
            status=status,
            exit_code=0,
            message=status.value,
            ledger_lines=[1] if status is EnumWorkLedgerAppendStatus.ACCEPTED else [],
            ledger_host="ledger",
            duration_ms=1,
        )


class _Clock:
    def now_epoch_s(self) -> float:
        return START

    def sleep(self, seconds: float) -> None:
        return None


_KEY_ProtocolLabFillStatusAppender: type[Any] = ProtocolLabFillStatusAppender
_KEY_ProtocolLabFillClock: type[Any] = ProtocolLabFillClock
_KEY_ProtocolMacStepJudge: type[Any] = ProtocolMacStepJudge


async def _handler() -> tuple[HandlerMacStepSurface, _Appender]:
    appender = _Appender()
    container = ModelONEXContainer()
    registry = container.service_registry
    await registry.register_instance(
        _KEY_ProtocolLabFillStatusAppender,
        appender,
    )
    await registry.register_instance(
        _KEY_ProtocolLabFillClock,
        _Clock(),
    )
    await registry.register_instance(
        _KEY_ProtocolMacStepJudge,
        HandlerMacStep(),
    )
    return HandlerMacStepSurface(container), appender


def _step(
    step_id: str = "q-1", reason: str = "mac-login"
) -> ModelMacStepSurfaceRequest:
    return ModelMacStepSurfaceRequest(
        operation="record_step",
        step_id=step_id,
        reason=reason,
        ticket="OMN-9",
        lane="finder-lane",
        repo="repo_a",
        brief="TASK: sign in to the Mac keychain and run the login step",
    )


def _row(ts: str, step_id: str) -> str:
    return (
        f"{ts} | STATUS | lane=finder | ticket=OMN-9 | kind=mac-step | step={step_id} "
        f"| repo=repo_a | terms=mac-login | brief-sha=abc | req=r-{step_id} | via=bus:h "
        f"| do the {step_id} step on the Mac"
    )


def _surface(lines: tuple[str, ...]) -> ModelMacStepSurfaceRequest:
    return ModelMacStepSurfaceRequest(
        operation="surface_open", ledger_lines=lines, now=NOW
    )


async def test_step_reason_missing_refused() -> None:
    handler, appender = await _handler()
    result = handler.handle(_step(reason=""))
    assert result.outcome == "refused"
    assert appender.sent == []


async def test_step_reason_unlisted_refused() -> None:
    handler, appender = await _handler()
    result = handler.handle(_step(reason="because"))
    assert result.outcome == "refused"
    assert appender.sent == []


@pytest.mark.parametrize("reason", MAC_STEP_REASONS)
async def test_step_reason_listed_appends_one_row(reason: str) -> None:
    handler, appender = await _handler()
    result = handler.handle(_step(reason=reason))
    assert result.outcome == "appended"
    assert len(appender.sent) == 1
    rows = appender.sent[0].rows
    assert "kind=mac-step" in rows
    assert "step=q-1" in rows
    assert reason in rows


async def test_step_reason_resend_duplicate() -> None:
    handler, _ = await _handler()
    assert handler.handle(_step()).outcome == "appended"
    assert handler.handle(_step()).outcome == "duplicate"


async def test_surface_once_two_open_steps() -> None:
    handler, appender = await _handler()
    lines = (_row("2026-12-17T01:00:00Z", "q-1"), _row("2026-12-17T02:00:00Z", "q-2"))
    first = handler.handle(_surface(lines))
    assert first.outcome == "surfaced"
    assert first.surfaced_step_ids == ("q-1", "q-2")
    assert len(appender.sent) == 2
    for row, step_id in zip(first.rows, ("q-1", "q-2"), strict=True):
        assert "| MSG |" in row
        assert "to=orchestrator-31d9-swarm" in row
        assert step_id in row
        assert f"do the {step_id} step on the Mac" in row
        assert "Closing rule" in row
    second = handler.handle(_surface(lines + first.rows))
    assert second.outcome == "none-open"
    assert len(appender.sent) == 2


async def test_surface_once_same_rows_resent_to_ledger_is_duplicate() -> None:
    """Rows not yet read back still do not append twice: the request id derives from the step id."""
    handler, _ = await _handler()
    lines = (_row("2026-12-17T01:00:00Z", "q-1"),)
    assert handler.handle(_surface(lines)).outcome == "surfaced"
    again = handler.handle(_surface(lines))
    assert again.rows == ()
    assert again.outcome == "none-open"


async def test_closed_step_not_surfaced() -> None:
    handler, appender = await _handler()
    lines = (
        _row("2026-12-17T01:00:00Z", "q-1"),
        "2026-12-17T01:30:00Z | CLAIM | lane=mac-lane | ticket=OMN-9 | item=mac-step:q-1",
        "2026-12-17T01:45:00Z | TERMINAL | lane=mac-lane | closes-CLAIM=2026-12-17T01:30:00Z | outcome=done",
    )
    result = handler.handle(_surface(lines))
    assert result.outcome == "none-open"
    assert appender.sent == []


async def test_step_reason_resend_after_a_later_clock_is_duplicate() -> None:
    """The ledger append node refuses one request id with other rows, and a resend carries a later timestamp."""

    class _Refusing(_Appender):
        async def append(
            self, request: ModelWorkLedgerAppendRequest, *, timeout_s: float
        ) -> ModelWorkLedgerAppendReceipt | None:
            return ModelWorkLedgerAppendReceipt(
                request_id=UUID(str(request.request_id)),
                status=EnumWorkLedgerAppendStatus.REFUSED,
                exit_code=65,
                message=f"request id {request.request_id} {CLASH_MARK}: ledger digest a",
                ledger_lines=[],
                ledger_host="ledger",
                duration_ms=1,
            )

    wired: ProtocolLabFillStatusAppender = _Refusing()
    container = ModelONEXContainer()
    registry = container.service_registry
    clock: ProtocolLabFillClock = _Clock()
    await registry.register_instance(ProtocolLabFillStatusAppender, wired)
    await registry.register_instance(ProtocolLabFillClock, clock)
    result = HandlerMacStepSurface(container).handle(_step())
    assert result.outcome == "duplicate"


async def test_surface_once_row_id_passes_the_ledger_grammar() -> None:
    """The append node refuses a MSG whose id is not its own timestamp and from= lane."""
    handler, appender = await _handler()
    result = handler.handle(_surface((_row("2026-12-17T03:00:00Z", "s1"),)))
    assert result.outcome == "surfaced"
    row = parse_row(appender.sent[0].rows.strip())
    assert row is not None
    assert _id_refusal(row, "from") is None
