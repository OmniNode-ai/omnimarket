# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""An observe-mode dry-run start writes nothing outside the process.

Acceptance criterion AC3 of the build-loop observe ticket: an observe-mode dry-run
start dispatches no build, fills no ticket and writes nothing to Linear or GitHub,
and a test refuses the opposite. Exemplar: the sibling start-route test in
``tests/unit/nodes/node_build_loop_orchestrator/test_observe_dry_run_start.py``.

Every route off the host is closed for the run: a socket connect or a subprocess
spawn (the two ways a Linear or GitHub write leaves the process) raises, and the
acting sub-handlers (close-out, ticket fill, classify, build dispatch) fail the
test when touched. The control run proves the same sentinels fire for a start that
is not an observe dry-run, so the zero in the observe run is not a dead probe.
"""

from __future__ import annotations

import json
import socket
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from omnibase_core.enums.enum_workflow_result import EnumWorkflowResult
from omnibase_core.event_bus.event_bus_inmemory import EventBusInmemory
from omnibase_infra.runtime.auto_wiring.discovery import discover_contracts_from_paths
from omnibase_infra.runtime.auto_wiring.handler_wiring import _make_dispatch_callback

from omnimarket.nodes.node_build_loop_orchestrator.handlers.handler_build_loop_orchestrator import (
    HandlerBuildLoopOrchestrator,
)
from omnimarket.nodes.node_build_loop_orchestrator.models.model_orchestrator_result import (
    ModelOrchestratorResult,
)
from tests.runtime_local_compat import RuntimeLocal

_CONTRACT_PATH = (
    Path(__file__).resolve().parents[3]
    / "src"
    / "omnimarket"
    / "nodes"
    / "node_build_loop_orchestrator"
    / "contract.yaml"
)
_TOPIC_START = "onex.cmd.omnimarket.build-loop-orchestrator-start.v1"
_ACTING = ("closeout", "rsd_fill", "classify", "dispatch")


def _payload(correlation_id: UUID, *, mode: str, dry_run: bool) -> dict[str, object]:
    return {
        "correlation_id": str(correlation_id),
        "mode": mode,
        "dry_run": dry_run,
        "max_cycles": 1,
        "skip_closeout": False,
        "max_tickets": 1,
        "requested_at": datetime.now(tz=UTC).isoformat(),
    }


class _ActingSubHandler:
    """A sub-handler that acts (close out, fill, classify, build); it counts its calls."""

    def __init__(self) -> None:
        self.calls = 0

    async def handle(self, *args: object, **kwargs: object) -> object:
        self.calls += 1
        raise RuntimeError("acting sub-handler reached")


class _OutboundAttempts:
    """Every attempt to leave the process (socket connect, subprocess spawn)."""

    def __init__(self) -> None:
        self.attempts: list[str] = []


@pytest.fixture
def closed_outbound(monkeypatch: pytest.MonkeyPatch) -> _OutboundAttempts:
    seen = _OutboundAttempts()

    def _refuse_connect(self: socket.socket, *args: Any, **kwargs: Any) -> None:
        seen.attempts.append(f"socket.connect {args!r}")
        raise OSError("outbound connection refused by the observe test")

    def _refuse_spawn(self: subprocess.Popen[Any], *args: Any, **kwargs: Any) -> None:
        seen.attempts.append(f"subprocess.Popen {args!r}")
        raise OSError("subprocess spawn refused by the observe test")

    monkeypatch.setattr(socket.socket, "connect", _refuse_connect)
    monkeypatch.setattr(subprocess.Popen, "__init__", _refuse_spawn)
    return seen


async def _run_start(
    payload: dict[str, object],
) -> tuple[dict[str, _ActingSubHandler], list[object]]:
    bus = EventBusInmemory()
    await bus.start()
    acting = {name: _ActingSubHandler() for name in _ACTING}
    handler = HandlerBuildLoopOrchestrator(
        closeout=acting["closeout"],
        rsd_fill=acting["rsd_fill"],
        classify=acting["classify"],
        dispatch=acting["dispatch"],
        event_bus=bus,
    )
    manifest = discover_contracts_from_paths([_CONTRACT_PATH])
    assert not manifest.errors
    handling = manifest.contracts[0].handler_routing
    assert handling is not None
    route = {str(r.topic): r for r in handling.handlers}[_TOPIC_START]
    callback = _make_dispatch_callback(handler, event_model=route.event_model)
    dispatch = await callback(
        {"payload": payload, "correlation_id": payload["correlation_id"]}
    )
    await bus.close()
    return acting, list(dispatch.output_events) if dispatch is not None else []


@pytest.mark.unit
async def test_observe_dry_run_start_writes_nothing_outside_the_process(
    closed_outbound: _OutboundAttempts,
) -> None:
    correlation_id = uuid4()
    acting, events = await _run_start(
        _payload(correlation_id, mode="observe", dry_run=True)
    )

    results = [e for e in events if isinstance(e, ModelOrchestratorResult)]
    assert len(results) == 1, events
    assert results[0].correlation_id == correlation_id
    assert results[0].cycles_failed == 0
    assert results[0].total_tickets_dispatched == 0
    assert {name: h.calls for name, h in acting.items()} == dict.fromkeys(_ACTING, 0)
    assert closed_outbound.attempts == [], json.dumps(closed_outbound.attempts)


@pytest.mark.unit
def test_observe_dry_run_start_through_runtime_local_completes_without_outbound(
    closed_outbound: _OutboundAttempts, tmp_path: Path
) -> None:
    """The start command run as deployed (RuntimeLocal binds the handler) completes and stays in-process.

    The direct dispatch callback above binds the start model whatever the handler
    names its parameter; RuntimeLocal binds only by the name ``request`` or a concrete
    model annotation, so this is the run that fails at the merge base with the merged
    fix reverted.
    """
    input_path = tmp_path / "start.json"
    input_path.write_text(json.dumps(_payload(uuid4(), mode="observe", dry_run=True)))
    runtime = RuntimeLocal(
        workflow_path=_CONTRACT_PATH,
        state_root=tmp_path / "state",
        input_path=input_path,
        timeout=60,
    )
    result = runtime.run()

    assert result == EnumWorkflowResult.COMPLETED, result
    assert closed_outbound.attempts == [], json.dumps(closed_outbound.attempts)


@pytest.mark.unit
async def test_observe_control_full_start_reaches_the_acting_sub_handlers(
    closed_outbound: _OutboundAttempts,
) -> None:
    """The opposite start (full mode, not a dry run) trips the same sentinels."""
    acting, _events = await _run_start(_payload(uuid4(), mode="full", dry_run=False))

    assert sum(h.calls for h in acting.values()) > 0
