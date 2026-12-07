# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A runtime-hosted handler call finishes inside the runtime's dispatch deadline (OMN-26316).

The dev runtime abandons a subscriber callback that has not returned after its dispatch deadline (600s) and reports itself
DEGRADED for the 300s grace after that; its container healthcheck fails on DEGRADED. The convergence orchestrator waited up to
its command timeout plus the caller's 300s slack (600 + 300 = 900s) for a host that never answered (h053), so every due tick
was abandoned at 600s and settled at 900s: degraded for 300 of every 600 seconds, the docker failing streak reached 10, and
the deploy agent's idle restore recreated the container. These tests pin the bound on each side of that seam.
"""

from __future__ import annotations

import contextlib
import threading
import time
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from omnibase_infra.event_bus.event_bus_inmemory import EventBusInmemory
from omnibase_infra.event_bus.models.config.model_kafka_event_bus_config import (
    ModelKafkaEventBusConfig,
)

from omnimarket.handlers.runtime_dispatch_budget import (
    RUNTIME_DISPATCH_BUDGET_SECONDS,
    RUNTIME_DISPATCH_DEADLINE_SECONDS,
    RUNTIME_DISPATCH_START_WINDOW_SECONDS,
)
from omnimarket.models.model_convergence_orchestrator import (
    EnumConvergenceHostOutcome,
    ModelConvergenceOrchestratorOverlay,
)
from omnimarket.models.model_lab_work_unit import (
    EnumLabWorkUnitStatus,
    ModelLabWorkUnitReceipt,
    ModelLabWorkUnitRequest,
)
from omnimarket.nodes.node_convergence_orchestrator.handlers.dispatch_convergence import (
    DispatchConvergenceUnits,
)
from omnimarket.nodes.node_gpu_power_caps_effect.handlers.sender_lab_work_bus import (
    SenderLabWorkBus,
)

pytestmark = pytest.mark.unit


def _request(timeout_seconds: int = 600) -> ModelLabWorkUnitRequest:
    return ModelLabWorkUnitRequest(
        work_unit_id=f"cv-{uuid.uuid4().hex[:16]}",
        target_host="h053",
        repo="OmniNode-ai/demo",
        commit_sha="0" * 40,
        argv=["true"],
        kind="other",
        timeout_seconds=timeout_seconds,
        lane="convergence",
    )


def _silent_bus_opener() -> Any:
    """A bus on which no lab-work host serves: every unit goes unanswered, as h053's did."""

    @contextlib.asynccontextmanager
    async def opener(
        lane: str | None, root: Path | None
    ) -> AsyncIterator[EventBusInmemory]:
        bus = EventBusInmemory(environment="local", group="budget-test")
        await bus.start()
        try:
            yield bus
        finally:
            await bus.close()

    return opener


def test_the_budget_is_read_from_the_runtime_deadline_and_leaves_room_under_it() -> (
    None
):
    declared = ModelKafkaEventBusConfig.model_fields[
        "consumer_dispatch_deadline_seconds"
    ].default
    assert declared == RUNTIME_DISPATCH_DEADLINE_SECONDS
    assert (
        RUNTIME_DISPATCH_START_WINDOW_SECONDS + RUNTIME_DISPATCH_BUDGET_SECONDS
        < RUNTIME_DISPATCH_DEADLINE_SECONDS
    )


def test_the_bus_sender_caps_its_wait_at_the_runtime_budget_by_default() -> None:
    """The cap is on by default: every runtime handler that builds this sender inherits it."""
    sender = SenderLabWorkBus("convergence", None, open_bus=_silent_bus_opener())
    assert sender.max_wait_seconds == RUNTIME_DISPATCH_BUDGET_SECONDS


def test_an_unanswered_unit_returns_at_the_cap_not_at_timeout_plus_slack() -> None:
    """Red before OMN-26316: the caller waited timeout + 300s slack (900s for a 600s unit) with no cap."""
    sender = SenderLabWorkBus(
        "convergence", None, open_bus=_silent_bus_opener(), max_wait_seconds=0.5
    )
    started = time.monotonic()
    receipt = sender.send(_request(timeout_seconds=600))
    elapsed = time.monotonic() - started

    assert elapsed < 5.0
    assert receipt.status is EnumLabWorkUnitStatus.INFRA_ERROR
    assert "runtime dispatch budget" in receipt.detail
    assert "h053" in receipt.detail


class _SlowSender:
    """Answers every unit after a delay, counting the hosts it was asked to send to."""

    def __init__(self, delay: float) -> None:
        self._delay = delay
        self.sent: list[str] = []
        self._lock = threading.Lock()

    def send(self, request: ModelLabWorkUnitRequest) -> ModelLabWorkUnitReceipt:
        with self._lock:
            self.sent.append(request.target_host)
        time.sleep(self._delay)
        return ModelLabWorkUnitReceipt(
            work_unit_id=request.work_unit_id,
            target_host=request.target_host,
            host=request.target_host,
            repo=request.repo,
            commit_sha=request.commit_sha,
            lane=request.lane,
            kind=request.kind,
            status=EnumLabWorkUnitStatus.INFRA_ERROR,
            detail="slow host",
        )


def _overlay(
    hosts: tuple[str, ...], max_parallel: int
) -> ModelConvergenceOrchestratorOverlay:
    command = {"timeout_seconds": 600, "kind": "other", "argv": ["true"]}
    return ModelConvergenceOrchestratorOverlay.model_validate(
        {
            "job_id": "convergence",
            "run_interval_seconds": 180,
            "grace_seconds": 120,
            "mode": "observe",
            "backend": "in_memory",
            "max_parallel_units": max_parallel,
            "lab_work": {
                "repo": "OmniNode-ai/demo",
                "commit_sha": "0" * 40,
                "lane": "convergence",
                "unit_id_prefix": "cv",
                "bus_lane": "convergence",
            },
            "observe_command": command,
            "act_command": command,
            "hosts": [{"name": h, "registry_root": "/r"} for h in hosts],
        }
    )


def test_a_host_whose_turn_starts_after_the_start_window_is_not_sent() -> None:
    """Red before OMN-26316: a second wave of hosts started after the first and could run a whole cap past it."""
    sender = _SlowSender(delay=0.3)
    dispatch = DispatchConvergenceUnits(
        _overlay(("h051", "h053"), max_parallel=1),
        sender,
        start_window_seconds=0.1,
    )

    results = {r.host: r for r in dispatch.dispatch()}

    assert sender.sent == ["h051"]
    assert results["h053"].outcome is EnumConvergenceHostOutcome.TIMED_OUT
    assert "not sent" in results["h053"].detail
    assert "runtime dispatch budget" in results["h053"].detail


def test_hosts_inside_one_wave_are_all_sent() -> None:
    sender = _SlowSender(delay=0.05)
    dispatch = DispatchConvergenceUnits(
        _overlay(("h051", "h053", "h201"), max_parallel=4),
        sender,
        start_window_seconds=0.1,
    )

    dispatch.dispatch()

    assert sorted(sender.sent) == ["h051", "h053", "h201"]
