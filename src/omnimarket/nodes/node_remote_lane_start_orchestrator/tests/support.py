# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Fakes and fixtures of the lane start golden scenarios: scripted pool, ledger and clock, synthetic overlay values."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, ClassVar

import pytest
from omnibase_spi.contracts.services import (
    ModelLaneHostPoolReading,
    ModelLaneHostPoolRequest,
    ModelLaneHostPoolSnapshot,
    ModelLaneReadEngineExitResult,
    ModelLaneStartEngineResult,
    ModelLaneStopEngineResult,
)

from omnimarket.handlers.node_overlay_reader import load_structured_overlay
from omnimarket.models.work_ledger_append import (
    ModelWorkLedgerAppendReceipt,
    ModelWorkLedgerAppendRequest,
)
from omnimarket.nodes.node_remote_lane_close_compute.handlers.handler_remote_lane_result import (
    HandlerRemoteLaneResult,
)
from omnimarket.nodes.node_remote_lane_compute.handlers.handler_remote_lane_placement import (
    HandlerRemoteLanePlacement,
)
from omnimarket.nodes.node_remote_lane_effect.handlers.handler_remote_lane_ref import (
    HandlerRemoteLaneRef,
)
from omnimarket.nodes.node_remote_lane_start_effect.adapters.adapter_scripted_transport import (
    ScriptedLaneHostTransport,
)
from omnimarket.nodes.node_remote_lane_start_effect.models.model_remote_lane_start_overlay import (
    ModelRemoteLaneStartEffectOverlay,
)
from omnimarket.nodes.node_remote_lane_start_orchestrator.models.model_remote_lane_start_orchestrator import (
    OVERLAY_ID,
    ModelRemoteLaneStartOverlay,
    ModelRemoteLaneStartRunRequest,
)
from omnimarket.nodes.node_remote_lane_start_orchestrator.orchestration.leader import (
    LaneStartLeader,
)
from omnimarket.nodes.node_work_ledger_append_effect.handlers.handler_work_ledger_append_effect import (
    HandlerWorkLedgerAppendEffect,
)
from omnimarket.nodes.node_work_ledger_append_effect.protocols import (
    LocalLedgerFile,
    ModelAppendCommandResult,
)
from tests.node_overlay_support import install_node_overlay

PRINCIPAL = "example-lane-principal"
SHA = "0123456789abcdef0123456789abcdef01234567"
LANE = "example-lane"
FINAL_PR = (
    '{"type":"result","is_error":false,"result":"opened pull request example#1\\n'
    'LANE_RESULT outcome=handed-off\\nDELEGATION delegated=0 reason=no-text-or-code"}'
)

EXIT_CODES = {
    "done": 0,
    "lane-error": 1,
    "unsupported-shape": 2,
    "no-host": 75,
    "repo-unresolved": 70,
    "claim-refused": 70,
    "already-claimed": 70,
    "setup-failed": 70,
    "start-failed": 70,
    "start-unresolved": 1,
    "stopped": 143,
    "stop-refused": 143,
}


def overlay_values(root: Path) -> dict[str, object]:
    """Every ``remote_lane_start`` key, synthetic, with paths under ``root``."""
    return {
        "ledger_path": str(root / "ledger.md"),
        "ledger_command": ["example-ledger-writer", "--append"],
        "outbox_dir": str(root / "outbox"),
        "pool_snapshot_path": str(root / "pool.json"),
        "supported_engines": ["claude_sonnet", "claude_opus"],
        "supported_placements": ["lab"],
        "poll_interval_seconds": 5,
        "writer_principal": PRINCIPAL,
        "requesting_host": "example-host",
        "claim_actor": "node:remote-lane-start",
        "claim_displaces": "a lane on the busy launching host",
        "claim_est_hours": 1,
        "exit_codes": EXIT_CODES,
        "ssh_argv": ["ssh", "{target}", "{command}"],
        "local_argv": ["sh", "-c"],
        "detach_argv": ["setsid"],
        "home_candidates": ["{home}/registry"],
        "engine_argv": ["engine", "--model", "{model}", "{brief_path}", "{workdir}"],
        "run_dir": str(root / "runs" / "{run_id}"),
        "start_timeout_seconds": 30,
        "prepare_timeout_seconds": 300,
        "stop_grace_seconds": 20,
        "receipt_dir": str(root / "receipts"),
    }


def install_overlay(
    monkeypatch: pytest.MonkeyPatch, root: Path, **changes: object
) -> dict[str, object]:
    values = {**overlay_values(root), **changes}
    install_node_overlay(monkeypatch, root / "overlays", OVERLAY_ID, values)
    return values


def load_overlays() -> tuple[
    ModelRemoteLaneStartOverlay, ModelRemoteLaneStartEffectOverlay
]:
    return (
        load_structured_overlay(OVERLAY_ID, ModelRemoteLaneStartOverlay),
        load_structured_overlay(OVERLAY_ID, ModelRemoteLaneStartEffectOverlay),
    )


@dataclass
class SteppingClock:
    """ProtocolClock: each read is one second later."""

    current: datetime = datetime(2026, 11, 2, 12, 0, 0, tzinfo=UTC)

    def now(self) -> datetime:
        self.current += timedelta(seconds=1)
        return self.current


@dataclass
class ScriptedPool:
    """ProtocolLaneHostPool: one snapshot."""

    synchronous_execution: ClassVar[bool] = True
    snapshot: ModelLaneHostPoolSnapshot
    requests: list[ModelLaneHostPoolRequest] = field(default_factory=list)

    def read_pool(self, request: ModelLaneHostPoolRequest) -> ModelLaneHostPoolSnapshot:
        self.requests.append(request)
        return self.snapshot


def host_reading(name: str = "host-a", **changes: object) -> ModelLaneHostPoolReading:
    values: dict[str, object] = {
        "name": name,
        "target": f"{name}.example.test",
        "engines": ("claude_sonnet",),
        "lane_slots": 3,
        "lane_cap": 4,
        "rank_free": 6.0,
        "mem_avail_gb": 32.0,
        **changes,
    }
    return ModelLaneHostPoolReading.model_validate(values)


def pool_with(*readings: ModelLaneHostPoolReading) -> ScriptedPool:
    return ScriptedPool(ModelLaneHostPoolSnapshot(readings=readings))


class FileLedgerWriter:
    """ProtocolLedgerAppendRunner: appends rows to a ledger file, records the call, optionally refuses (exit 65)."""

    def __init__(self, path: Path, calls: list[str], *, refuse: bool = False) -> None:
        self.path = path
        self.calls = calls
        self.refuse = refuse

    def append(self, rows: str) -> ModelAppendCommandResult:
        self.calls.append("ledger:append")
        if self.refuse:
            return ModelAppendCommandResult(exit_code=65, stderr="refused")
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(rows if rows.endswith("\n") else rows + "\n")
        return ModelAppendCommandResult(exit_code=0)


class FileLedgerStore:
    """ProtocolWorkLedgerStore over a ledger file and an in-memory outbox."""

    def __init__(self, path: Path, queued: Iterable[str] = ()) -> None:
        self.path = path
        self.queued = tuple(queued)
        # True: the lane has written its own TERMINAL for the CLAIM on the ledger.
        self.lane_wrote_own_terminal = False

    def rows_for_lane(self, lane: str) -> tuple[str, ...]:
        if not self.path.exists():
            return ()
        rows = tuple(
            line
            for line in self.path.read_text(encoding="utf-8").splitlines()
            if f"lane={lane}" in line.split(" | ")
        )
        if not self.lane_wrote_own_terminal:
            return rows
        claim = next(r for r in rows if " | CLAIM | " in r).split(" | ")[0]
        return (
            *rows,
            f"2026-11-02T12:30:00Z | TERMINAL | lane={lane} | ticket=OMN-1 | outcome=handed-off | closes-CLAIM={claim}",
        )

    def queued_rows(self, lane: str, run_id: str) -> tuple[str, ...]:
        return self.queued


class RecordingAppend(HandlerWorkLedgerAppendEffect):
    """The real append effect that also records the requesting host of every request."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.requesting_hosts: list[str] = []

    def handle(
        self,
        request: ModelWorkLedgerAppendRequest,
        *,
        writer_principal: str | None = None,
    ) -> ModelWorkLedgerAppendReceipt:
        self.requesting_hosts.append(request.requesting_host)
        return super().handle(request, writer_principal=writer_principal)


def new_append_effect(
    path: Path, calls: list[str], *, refuse: bool = False
) -> RecordingAppend:
    return RecordingAppend(
        FileLedgerWriter(path, calls, refuse=refuse),
        LocalLedgerFile(path),
        "example-ledger-host",
        writer_principals=[PRINCIPAL],
    )


def run_request(**changes: object) -> ModelRemoteLaneStartRunRequest:
    values: dict[str, object] = {
        "lane": LANE,
        "run_id": "run-1",
        "attempt": 1,
        "key": "floor:line-1:task-1",
        "ticket": "OMN-1",
        "engine": "claude_sonnet",
        "model": "sonnet",
        "repo": "example",
        "owner": "ExampleOrg",
        "sha": SHA,
        "brief_path": "/tmp/brief.md",
        **changes,
    }
    return ModelRemoteLaneStartRunRequest.model_validate(values)


@dataclass
class Rig:
    handler: LaneStartLeader
    append: RecordingAppend
    transport: ScriptedLaneHostTransport
    calls: list[str]
    ledger: Path
    store: FileLedgerStore


def build_rig(
    root: Path,
    *,
    pool: ScriptedPool | None = None,
    transport_kwargs: Mapping[str, Any] | None = None,
    refuse_claim: bool = False,
    queued: Iterable[str] = (),
    sleep: Callable[[float], None] | None = None,
    append: RecordingAppend | None = None,
    calls: list[str] | None = None,
) -> Rig:
    """The orchestrator over scripted seams; the overlay must be installed first (``install_overlay``)."""
    shared: list[str] = calls if calls is not None else []
    overlay, start_overlay = load_overlays()
    ledger = Path(overlay.ledger_path)
    ledger.parent.mkdir(parents=True, exist_ok=True)
    ledger.touch()
    transport = ScriptedLaneHostTransport(calls=shared, **dict(transport_kwargs or {}))
    store = FileLedgerStore(ledger, queued)
    appender = append or new_append_effect(ledger, shared, refuse=refuse_claim)
    handler = LaneStartLeader(
        pool=pool or pool_with(host_reading()),
        transport=transport,
        store=store,
        clock=SteppingClock(),
        overlay=overlay,
        start_overlay=start_overlay,
        append=appender,
        placement=HandlerRemoteLanePlacement(),
        close=HandlerRemoteLaneResult(),
        ref=HandlerRemoteLaneRef(),
        sleep=sleep or (lambda _seconds: None),
    )
    return Rig(handler, appender, transport, shared, ledger, store)


def exits(*codes: int | None) -> list[ModelLaneReadEngineExitResult]:
    """A scripted exit sequence: None is running, an int is the exit code."""
    return [
        ModelLaneReadEngineExitResult(running=True)
        if code is None
        else ModelLaneReadEngineExitResult(running=False, exit_code=code)
        for code in codes
    ]


def engine_ok_logs() -> list[list[str]]:
    return [[], [FINAL_PR]]


__all__ = [
    "FINAL_PR",
    "LANE",
    "SHA",
    "ModelLaneStartEngineResult",
    "ModelLaneStopEngineResult",
    "Rig",
    "build_rig",
    "engine_ok_logs",
    "exits",
    "host_reading",
    "install_overlay",
    "overlay_values",
    "pool_with",
    "run_request",
]
