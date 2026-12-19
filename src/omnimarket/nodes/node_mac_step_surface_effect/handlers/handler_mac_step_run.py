# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerMacStepRun: run each open mac-launchd step whose command is declared, and close it (OMN-27861).

``handle(request: ModelMacStepSurfaceRequest) -> ModelMacStepSurfaceResult`` for the ``run_open`` operation.

An open step is a ``kind=mac-step`` STATUS row no CLAIM ``item=mac-step:<id>`` follows. When its reason is ``mac-launchd`` and its
``command=`` cell is on the closed list below with arguments that match the declared patterns, this handler appends the CLAIM, calls the
injected runner once with the fixed argv, and appends one TERMINAL with the outcome, the exit code and the last 400 characters of
output. The CLAIM comes first, so a step is never open once it has been taken: a crash between the run and the TERMINAL does not run it
twice. A step that exits non-zero is closed ``outcome=failed`` and surfaced once to the orchestrator with the tail. A step whose reason
is not ``mac-launchd``, or whose command is not declared, is never run and is surfaced once.
"""

from __future__ import annotations

import asyncio
import re
import socket
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from omnimarket.models.mac_step.model_mac_step import ModelMacStep, ModelMacStepRequest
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
from omnimarket.nodes.node_mac_step_surface_effect.protocols.protocol_lab_fill_ports import (
    ProtocolLabFillClock,
    ProtocolLabFillStatusAppender,
)

from ..models.model_mac_step_surface import (
    ModelMacStepSurfaceRequest,
    ModelMacStepSurfaceResult,
)
from ..protocols import ProtocolMacStepJudge, ProtocolMacStepRunner

if TYPE_CHECKING:
    from omnibase_core.container import ModelONEXContainer

__all__: list[str] = [
    "DECLARED_COMMANDS",
    "KICKSTART_LOAD_BAR",
    "HandlerMacStepRun",
    "build_argv",
]

_KEY_ProtocolLabFillStatusAppender: type[Any] = ProtocolLabFillStatusAppender
_KEY_ProtocolLabFillClock: type[Any] = ProtocolLabFillClock
_KEY_ProtocolMacStepJudge: type[Any] = ProtocolMacStepJudge
_KEY_ProtocolMacStepRunner: type[Any] = ProtocolMacStepRunner
RUN_LANE = "mac-step-run"
_TAIL = 400
_MAX_OPEN = 10_000
_SURFACE_KIND = "mac-step-surface"
_FAILED_KIND = "mac-step-failed"
# The closed list of commands a mac-launchd step may carry.
DECLARED_COMMANDS: tuple[str, ...] = (
    "install-branch",
    "install-revert",
    "kickstart-unit",
)
# The branch is one path-safe word; never main, never a path that climbs.
_BRANCH = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,127}$")
_UNIT_LABEL = re.compile(r"^ai\.omninode\.[a-z0-9][a-z0-9.-]{0,95}$")
# A kickstart waits for the next tick while the host's load per core is at or over this bar.
KICKSTART_LOAD_BAR = 4.0


def _cell(value: str) -> str:
    return " ".join(value.replace("|", "/").split())


def _install_repo(parts: list[str], accepted: tuple[str, ...]) -> str | None:
    return parts[0] if parts and parts[0] in accepted else None


def build_argv(
    command: str, request: ModelMacStepSurfaceRequest
) -> tuple[tuple[str, ...] | None, str]:
    """The fixed argv a declared command stands for, or None and why it is refused."""
    words = command.split()
    if not words:
        return None, "the step carries no command"
    name, args = words[0], words[1:]
    installer = ("python3", request.installer_script)
    host = request.host or socket.gethostname().split(".", 1)[0]
    if name == "install-branch":
        repo = _install_repo(args, request.install_repos)
        if repo is None or len(args) != 2:
            return (
                None,
                "install-branch takes a repository the host declares and one branch",
            )
        branch = args[1]
        if branch == "main" or ".." in branch or not _BRANCH.match(branch):
            return None, f"branch {branch!r} is not allowed"
        return (
            *installer,
            "install-branch",
            repo,
            "--branch",
            branch,
            "--host",
            host,
        ), ""
    if name == "install-revert":
        repo = _install_repo(args, request.install_repos)
        if repo is None or len(args) != 1:
            return None, "install-revert takes one repository the host declares"
        return (*installer, "install-branch", repo, "--revert", "--host", host), ""
    if name == "kickstart-unit":
        if len(args) != 1 or not _UNIT_LABEL.match(args[0]):
            return None, "kickstart-unit takes one unit label under ai.omninode."
        return ("launchctl", "kickstart", "-k", f"gui/{request.gui_uid}/{args[0]}"), ""
    return None, f"command {name!r} is not one of {', '.join(DECLARED_COMMANDS)}"


def _surfaced(lines: tuple[str, ...], kind: str) -> set[str]:
    done: set[str] = set()
    for line in lines:
        cells = [c.strip() for c in line.split("|")]
        if len(cells) > 1 and cells[1] == "MSG" and f"kind={kind}" in cells:
            done.update(c.removeprefix("step=") for c in cells if c.startswith("step="))
    return done


def _await(
    appender: ProtocolLabFillStatusAppender,
    message: ModelWorkLedgerAppendRequest,
    timeout_s: float,
) -> ModelWorkLedgerAppendReceipt | None:
    async def _go() -> ModelWorkLedgerAppendReceipt | None:
        return await appender.append(message, timeout_s=timeout_s)

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(_go())
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, _go()).result()


class HandlerMacStepRun:
    """Run the declared open steps through an injected runner and close each with its rows."""

    def __init__(self, container: ModelONEXContainer) -> None:
        self._container = container

    @property
    def _appender(self) -> ProtocolLabFillStatusAppender:
        service: ProtocolLabFillStatusAppender = self._container.get_service(
            _KEY_ProtocolLabFillStatusAppender
        )
        return service

    @property
    def _clock(self) -> ProtocolLabFillClock:
        service: ProtocolLabFillClock = self._container.get_service(
            _KEY_ProtocolLabFillClock
        )
        return service

    @property
    def _judge(self) -> ProtocolMacStepJudge:
        service: ProtocolMacStepJudge = self._container.get_service(
            _KEY_ProtocolMacStepJudge
        )
        return service

    @property
    def _runner(self) -> ProtocolMacStepRunner:
        service: ProtocolMacStepRunner = self._container.get_service(
            _KEY_ProtocolMacStepRunner
        )
        return service

    def _append(
        self,
        request: ModelMacStepSurfaceRequest,
        kind: str,
        key: str,
        plain: str,
    ) -> bool:
        host = socket.gethostname().split(".", 1)[0]
        req = request_id(kind, key)
        message = ModelWorkLedgerAppendRequest(
            request_id=req,
            ledger_id=request.ledger_id,
            rows=stamp_row(plain, req, host) + "\n",
            requested_by_lane=RUN_LANE,
            requesting_host=host,
            requested_at=datetime.fromtimestamp(self._clock.now_epoch_s(), UTC),
        )
        try:
            receipt = _await(self._appender, message, request.timeout_s)
        except (OSError, RuntimeError, ValueError):
            return False
        return receipt is not None and receipt.status in (
            EnumWorkLedgerAppendStatus.ACCEPTED,
            EnumWorkLedgerAppendStatus.DUPLICATE,
        )

    def _msg(
        self,
        request: ModelMacStepSurfaceRequest,
        now: str,
        kind: str,
        step: ModelMacStep,
        text: str,
    ) -> str:
        return " | ".join(
            [
                now,
                "MSG",
                f"from={RUN_LANE}",
                f"to={request.orchestrator_lane}",
                f"id={now}-{RUN_LANE}-{kind}-{step.step_id}",
                f"ticket={step.ticket}" if step.ticket else "ticket=none",
                f"kind={kind}",
                f"step={step.step_id}",
                _cell(text),
            ]
        )

    def handle(self, request: ModelMacStepSurfaceRequest) -> ModelMacStepSurfaceResult:
        now = request.now or iso_utc(self._clock.now_epoch_s())
        open_result = self._judge.handle(
            ModelMacStepRequest(
                ledger_lines=request.ledger_lines, now=now, limit=_MAX_OPEN
            )
        )
        surfaced = _surfaced(request.ledger_lines, _SURFACE_KIND)
        rows: list[str] = []
        ran: list[str] = []
        failures: list[str] = []

        def send(kind: str, step: ModelMacStep, text: str) -> None:
            plain = self._msg(request, now, kind, step, text)
            if self._append(request, f"{RUN_LANE}-{kind}", step.step_id, plain):
                rows.append(plain)
            else:
                failures.append(f"{step.step_id}: {kind} append failed")

        for step in open_result.open_steps:
            reason = step.terms[0] if step.terms else ""
            argv: tuple[str, ...] | None = None
            refusal = ""
            if reason != "mac-launchd":
                refusal = f"reason {reason or 'none'} is never run here"
            else:
                argv, refusal = build_argv(step.command, request)
            if argv is None:
                if step.step_id not in surfaced:
                    send(
                        _SURFACE_KIND,
                        step,
                        f"Mac step {step.step_id} is open and not run: {refusal}. {_cell(step.lane_brief)}",
                    )
                continue
            if (
                argv[0] == "launchctl"
                and self._runner.load_per_core() >= KICKSTART_LOAD_BAR
            ):
                continue
            self._close(request, now, step, argv, rows, ran, failures, send)
        outcome = (
            "error" if failures and not rows else "ran" if ran or rows else "none-open"
        )
        return ModelMacStepSurfaceResult(
            outcome=outcome,
            surfaced_step_ids=(),
            run_step_ids=tuple(ran),
            rows=tuple(rows),
            message="; ".join(failures)[:2000],
        )

    def _close(
        self,
        request: ModelMacStepSurfaceRequest,
        now: str,
        step: ModelMacStep,
        argv: tuple[str, ...],
        rows: list[str],
        ran: list[str],
        failures: list[str],
        send: Callable[[str, ModelMacStep, str], None],
    ) -> None:
        ticket = step.ticket or "none"
        claim = " | ".join(
            [
                now,
                "CLAIM",
                f"lane={RUN_LANE}",
                f"ticket={ticket}",
                "actor=script:mac-step-run",
                "model=none",
                f"item=mac-step:{step.step_id}",
                "worktree=none",
                f"scope=run the declared command {step.command.split()[0]} for step {step.step_id}",
                f"est ~0.01 lane-hours; displaces nothing; ({ticket})",
            ]
        )
        if not self._append(request, f"{RUN_LANE}-claim", step.step_id, claim):
            failures.append(f"{step.step_id}: claim append failed, not run")
            return
        rows.append(claim)
        outcome = self._runner.run(argv, timeout_s=request.run_timeout_s)
        ran.append(step.step_id)
        status = "done" if outcome.exit_code == 0 else "failed"
        tail = _cell(outcome.output)[-_TAIL:]
        terminal = " | ".join(
            [
                now,
                "TERMINAL",
                f"lane={RUN_LANE}",
                f"ticket={ticket}",
                f"closes-CLAIM={now}",
                f"outcome={status}",
                f"exit={outcome.exit_code}",
                "friction=none",
                "worktree=none",
                "delegated=0",
                "delegation_reason=not-attempted:script",
                f"output: {tail}",
            ]
        )
        if self._append(request, f"{RUN_LANE}-terminal", step.step_id, terminal):
            rows.append(terminal)
        else:
            failures.append(f"{step.step_id}: terminal append failed")
        if status == "failed":
            send(
                _FAILED_KIND,
                step,
                f"Mac step {step.step_id} failed with exit {outcome.exit_code}: {tail}",
            )
