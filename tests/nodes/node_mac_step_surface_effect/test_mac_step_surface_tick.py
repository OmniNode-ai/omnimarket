# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One tick of the Mac-step surface host unit reads the ledger and surfaces each open step once (OMN-27737)."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from uuid import UUID

import pytest

from omnimarket.models.model_point_query import ModelPointQuery
from omnimarket.models.work_ledger_append import (
    EnumWorkLedgerAppendStatus,
    ModelWorkLedgerAppendReceipt,
    ModelWorkLedgerAppendRequest,
)
from omnimarket.nodes.node_mac_step_surface_effect.handlers.handler_mac_step_surface import (
    HandlerMacStepSurface,
)
from omnimarket.nodes.node_mac_step_surface_effect.models.model_mac_step_surface_tick import (
    ModelMacStepSurfaceTickSettings,
)
from omnimarket.nodes.node_mac_step_surface_effect.protocols.protocol_lab_fill_ports import (
    ProtocolLabFillStatusAppender,
)
from omnimarket.nodes.node_mac_step_surface_effect.runtime_mac_step_surface_tick import (
    _container,
    main,
    read_rows,
    run_tick,
)
from omnimarket.nodes.node_work_ledger_reader_effect.adapters.point_read_adapters import (
    ModelPointAnswer,
)

pytestmark = pytest.mark.unit

SETTINGS = ModelMacStepSurfaceTickSettings(ledger_read_command="")
NOW = datetime(2026, 12, 17, 5, 0, 0, tzinfo=UTC)
STATUS = (
    "2026-12-17T04:00:00Z | STATUS | lane=finder | ticket=OMN-9 | kind=mac-step | step={step} "
    "| repo=repo_a | terms=mac-login | brief-sha=abc | req=r-{step} | via=bus:h | do {step} on the Mac"
)
CLAIM = "2026-12-17T04:10:00Z | CLAIM | lane=mac | ticket=OMN-9 | item=mac-step:{step} | take it"


class _Source:
    """Answers each read with the rows of its kind and records every query."""

    def __init__(self, rows: list[str], error: str = "") -> None:
        self._rows = rows
        self._error = error
        self.queries: list[ModelPointQuery] = []

    def read(self, query: ModelPointQuery) -> ModelPointAnswer:
        self.queries.append(query)
        if self._error:
            return ModelPointAnswer(error=self._error)
        kind = query.kinds[0]
        return ModelPointAnswer(lines=[r for r in self._rows if f"| {kind} |" in r])


class _Appender:
    def __init__(self, rows: list[str] | None = None) -> None:
        self.sent: list[ModelWorkLedgerAppendRequest] = []
        self._ledger = rows if rows is not None else []

    async def append(
        self, request: ModelWorkLedgerAppendRequest, *, timeout_s: float
    ) -> ModelWorkLedgerAppendReceipt | None:
        self.sent.append(request)
        self._ledger.extend(request.rows.strip().splitlines())
        return ModelWorkLedgerAppendReceipt(
            request_id=UUID(str(request.request_id)),
            status=EnumWorkLedgerAppendStatus.ACCEPTED,
            exit_code=0,
            message="accepted",
            ledger_lines=[1],
            ledger_host="ledger",
            duration_ms=1,
        )


def _handler(appender: _Appender) -> HandlerMacStepSurface:
    wired: ProtocolLabFillStatusAppender = appender
    return HandlerMacStepSurface(asyncio.run(_container(wired)))


def test_tick_surfaces_two_open_steps_then_none_on_a_second_tick() -> None:
    ledger = [STATUS.format(step="s1"), STATUS.format(step="s2")]
    appender = _Appender(ledger)
    code, evidence = run_tick(
        source=_Source(ledger),
        handler=_handler(appender),
        settings=SETTINGS,
        now=NOW,
    )
    assert code == 0
    assert evidence["surfaced_step_ids"] == ["s1", "s2"]
    assert len(appender.sent) == 2
    code, evidence = run_tick(
        source=_Source(ledger),
        handler=_handler(appender),
        settings=SETTINGS,
        now=NOW,
    )
    assert code == 0
    assert evidence["surfaced_step_ids"] == []
    assert len(appender.sent) == 2


def test_tick_skips_a_step_a_claim_took() -> None:
    ledger = [STATUS.format(step="s1"), CLAIM.format(step="s1")]
    appender = _Appender(ledger)
    code, evidence = run_tick(
        source=_Source(ledger),
        handler=_handler(appender),
        settings=SETTINGS,
        now=NOW,
    )
    assert code == 0
    assert evidence["surfaced_step_ids"] == []
    assert appender.sent == []


def test_tick_reads_the_status_claim_and_surfacing_msg_kinds() -> None:
    source = _Source([])
    read_rows(source, now=NOW, settings=SETTINGS)
    assert [(q.kinds, q.term) for q in source.queries] == [
        (("STATUS",), "kind=mac-step"),
        (("CLAIM",), "item=mac-step:"),
        (("MSG",), "kind=mac-step-surface"),
    ]


def test_unread_ledger_ends_the_tick_without_an_append() -> None:
    appender = _Appender()
    code, evidence = run_tick(
        source=_Source([], error="read-command-exit-1"),
        handler=_handler(appender),
        settings=SETTINGS,
        now=NOW,
    )
    assert code == 2
    assert evidence["state"] == "UNREAD"
    assert appender.sent == []


def test_probe_reads_nothing_and_exits_zero() -> None:
    assert main(["--probe"], settings=SETTINGS) == 0


def test_missing_read_command_is_refused() -> None:
    assert main([], settings=SETTINGS) == 2
