# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""run_open: a Mac launchd tick runs each open mac-launchd step whose command is declared, and closes it (OMN-27861)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

import pytest
from omnibase_core.container import ModelONEXContainer

from omnimarket.models.work_ledger_append import (
    EnumWorkLedgerAppendStatus,
    ModelWorkLedgerAppendReceipt,
    ModelWorkLedgerAppendRequest,
)
from omnimarket.nodes.node_mac_step_compute.handlers.handler_mac_step import (
    HandlerMacStep,
)
from omnimarket.nodes.node_mac_step_surface_effect.handlers.handler_mac_step_run import (
    HandlerMacStepRun,
)
from omnimarket.nodes.node_mac_step_surface_effect.handlers.handler_mac_step_surface import (
    HandlerMacStepSurface,
)
from omnimarket.nodes.node_mac_step_surface_effect.models.model_mac_step_run import (
    ModelMacStepRunOutcome,
)
from omnimarket.nodes.node_mac_step_surface_effect.models.model_mac_step_surface import (
    ModelMacStepSurfaceRequest,
)
from omnimarket.nodes.node_mac_step_surface_effect.protocols import (
    ProtocolMacStepJudge,
    ProtocolMacStepRunHandler,
    ProtocolMacStepRunner,
)
from omnimarket.nodes.node_mac_step_surface_effect.protocols.protocol_lab_fill_ports import (
    ProtocolLabFillClock,
    ProtocolLabFillStatusAppender,
)

pytestmark = pytest.mark.unit

NOW = "2026-12-18T10:00:00Z"
START = 1_797_588_000.0
SCRIPT = "/opt/onex/adopt_merged.py"
HOST = "mac-a"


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


@dataclass
class _Runner:
    exit_code: int = 0
    output: str = "ok"
    load: float = 0.1
    calls: list[tuple[str, ...]] = field(default_factory=list)

    def run(self, argv: tuple[str, ...], *, timeout_s: float) -> ModelMacStepRunOutcome:
        self.calls.append(argv)
        return ModelMacStepRunOutcome(exit_code=self.exit_code, output=self.output)

    def load_per_core(self) -> float:
        return self.load


_KEY_ProtocolLabFillStatusAppender: type[Any] = ProtocolLabFillStatusAppender
_KEY_ProtocolLabFillClock: type[Any] = ProtocolLabFillClock
_KEY_ProtocolMacStepJudge: type[Any] = ProtocolMacStepJudge
_KEY_ProtocolMacStepRunHandler: type[Any] = ProtocolMacStepRunHandler
_KEY_ProtocolMacStepRunner: type[Any] = ProtocolMacStepRunner


async def _handler(
    runner: _Runner,
) -> tuple[HandlerMacStepSurface, _Appender]:
    appender = _Appender()
    container = ModelONEXContainer()
    registry = container.service_registry
    await registry.register_instance(_KEY_ProtocolLabFillStatusAppender, appender)
    await registry.register_instance(_KEY_ProtocolLabFillClock, _Clock())
    await registry.register_instance(_KEY_ProtocolMacStepJudge, HandlerMacStep())
    await registry.register_instance(_KEY_ProtocolMacStepRunner, runner)
    await registry.register_instance(
        _KEY_ProtocolMacStepRunHandler,
        HandlerMacStepRun(container),
    )
    return HandlerMacStepSurface(container), appender


def _row(step_id: str, reason: str = "mac-launchd", command: str | None = None) -> str:
    cells = [
        "2026-12-18T09:00:00Z",
        "STATUS",
        "lane=finder",
        "ticket=OMN-9",
        "kind=mac-step",
        f"step={step_id}",
        "repo=repo_a",
        f"terms={reason}",
    ]
    if command is not None:
        cells.append(f"command={command}")
    cells += ["brief-sha=abc", f"do the {step_id} step on the Mac"]
    return " | ".join(cells)


def _run_open(lines: tuple[str, ...]) -> ModelMacStepSurfaceRequest:
    return ModelMacStepSurfaceRequest(
        operation="run_open",
        ledger_lines=lines,
        now=NOW,
        host=HOST,
        installer_script=SCRIPT,
        install_repos=("repo_a", "repo_b"),
    )


@pytest.mark.parametrize(
    "command",
    [
        "",
        "rm -rf /tmp/x",
        "install-branch repo_a main",
        "install-branch other_repo omn-1-x",
        "install-branch repo_a omn-1-x;reboot",
        "install-branch repo_a ../omn-1",
        "install-revert other_repo",
        "kickstart-unit com.apple.Finder",
        "kickstart-unit ai.omninode",
        "kickstart-unit ai.omninode.x extra",
    ],
)
async def test_command_not_declared(command: str) -> None:
    runner = _Runner()
    handler, appender = await _handler(runner)
    lines = (_row("q-1", command=command),)
    result = handler.handle(_run_open(lines))
    assert runner.calls == []
    assert result.run_step_ids == ()
    joined = "".join(r.rows for r in appender.sent)
    assert "| CLAIM |" not in joined
    assert "| TERMINAL |" not in joined
    # refused once: a second pass over the rows now holding the surfacing MSG sends nothing more
    again = handler.handle(_run_open(lines + result.rows))
    assert runner.calls == []
    assert again.rows == ()


async def test_declared_commands_build_exact_argv() -> None:
    runner = _Runner()
    handler, _ = await _handler(runner)
    lines = (
        _row("q-1", command="install-branch repo_a omn-27800-x"),
        _row("q-2", command="install-revert repo_b"),
        _row("q-3", command="kickstart-unit ai.omninode.job-log-filler"),
    )
    handler.handle(_run_open(lines))
    assert runner.calls[0] == (
        "python3",
        SCRIPT,
        "install-branch",
        "repo_a",
        "--branch",
        "omn-27800-x",
        "--host",
        HOST,
    )
    assert runner.calls[1] == (
        "python3",
        SCRIPT,
        "install-branch",
        "repo_b",
        "--revert",
        "--host",
        HOST,
    )
    assert runner.calls[2][:3] == ("launchctl", "kickstart", "-k")
    assert runner.calls[2][3].endswith("/ai.omninode.job-log-filler")


async def test_kickstart_over_load_bar_waits() -> None:
    runner = _Runner(load=9.0)
    handler, appender = await _handler(runner)
    handler.handle(_run_open((_row("q-1", command="kickstart-unit ai.omninode.x"),)))
    assert runner.calls == []
    assert appender.sent == []


async def test_run_once_closes_step() -> None:
    output = "a" * 600 + "TAIL-END"
    runner = _Runner(exit_code=0, output=output)
    handler, _ = await _handler(runner)
    lines = (_row("q-1", command="install-branch repo_a omn-27800-x"),)
    first = handler.handle(_run_open(lines))
    assert len(runner.calls) == 1
    claims = [r for r in first.rows if "| CLAIM |" in r]
    terminals = [r for r in first.rows if "| TERMINAL |" in r]
    assert len(claims) == 1
    assert len(terminals) == 1
    assert "item=mac-step:q-1" in claims[0]
    assert "outcome=done" in terminals[0]
    assert "exit=0" in terminals[0]
    assert terminals[0].rstrip().endswith(output[-400:])
    assert output[-401:] not in terminals[0]
    second = handler.handle(_run_open(lines + first.rows))
    assert len(runner.calls) == 1
    assert second.rows == ()


async def test_failed_step_closed_and_other_reasons_not_run() -> None:
    runner = _Runner(exit_code=3, output="boom: no such branch")
    handler, _ = await _handler(runner)
    others = tuple(
        _row(f"q-{i}", reason=r, command="install-branch repo_a omn-1-x")
        for i, r in enumerate(("mac-login", "mac-only-data", "operator-decision"), 2)
    )
    lines = (
        _row("q-1", command="install-branch repo_a omn-1-x"),
        *others,
    )
    first = handler.handle(_run_open(lines))
    assert len(runner.calls) == 1
    terminals = [r for r in first.rows if "| TERMINAL |" in r]
    assert len(terminals) == 1
    assert "outcome=failed" in terminals[0]
    assert "exit=3" in terminals[0]
    msgs = [r for r in first.rows if "| MSG |" in r]
    assert any("step=q-1" in m and "boom: no such branch" in m for m in msgs)
    for step in ("q-2", "q-3", "q-4"):
        assert sum(f"step={step}" in m for m in msgs) == 1
    second = handler.handle(_run_open(lines + first.rows))
    assert len(runner.calls) == 1
    assert second.rows == ()
