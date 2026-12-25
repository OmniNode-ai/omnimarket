# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28298: the claim store runs off the loop and still claims once.

The claim port writes its store synchronously. Called on the event loop, a slow
disk stopped every other run, the heartbeat and command intake. These drive the
real handlers with a store whose calls block, and pin that the loop keeps
running and that one command, or one reused correlation, still dispatches once.
"""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Coroutine
from datetime import UTC, datetime
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from omnibase_core.models.delegation.wire import (
    EnumDelegationTerminalFailureCause,
    ModelDelegationCompleted,
)
from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope
from omnibase_infra.runtime.dispatch_envelope_context import bind_dispatch_envelope
from omnibase_infra.runtime.models.model_runtime_tick import ModelRuntimeTick

from omnimarket.models.delegation.wire.model_delegate_skill_request import (
    ModelDelegateSkillRequest,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.handlers.handler_delegate_skill import (
    HandlerDelegateSkill,
    ProtocolDelegationDispatchPort,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.handlers.handler_delegation_reaper import (
    HandlerDelegationReaper,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.handlers.handler_delegation_recovery import (
    HandlerDelegationRecovery,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_delegation_claim import (
    DelegationClaimPort,
    ProtocolDelegationReaperPort,
    ProtocolDelegationRecoveryPort,
)
from omnimarket.projection.sqlite_database import SqliteDatabaseAdapter

pytestmark = pytest.mark.unit


class _RecordingPort:
    """Counts dispatches and stays in flight long enough for a duplicate to arrive."""

    def __init__(self) -> None:
        self.dispatches: int = 0

    async def dispatch(self, **_kwargs: Any) -> dict[str, object]:
        self.dispatches += 1
        await asyncio.sleep(0.05)
        raise RuntimeError("recorded; no provider in this test")


class _SlowClaimPort(DelegationClaimPort):
    """Subclass that injects time.sleep into the three store calls."""

    def __init__(
        self,
        database: SqliteDatabaseAdapter,
        *,
        sleep_duration: float = 0.0,
        sleep_after_super: bool = False,
    ) -> None:
        super().__init__(database=database)
        self._sleep_duration = sleep_duration
        self._sleep_after_super = sleep_after_super
        self.claims_won = 0
        self.claim_threads: set[int] = set()
        self.call_counts: dict[str, int] = {
            "conflicting_delivery": 0,
            "claim": 0,
            "record_terminal": 0,
        }

    def conflicting_delivery(self, *args: Any, **kwargs: Any) -> Any:
        self.call_counts["conflicting_delivery"] += 1
        if not self._sleep_after_super:
            time.sleep(self._sleep_duration)
        result = super().conflicting_delivery(*args, **kwargs)
        if self._sleep_after_super:
            time.sleep(self._sleep_duration)
        return result

    def claim(self, *args: Any, **kwargs: Any) -> Any:
        self.call_counts["claim"] += 1
        self.claim_threads.add(threading.get_ident())
        time.sleep(self._sleep_duration)
        outcome = super().claim(*args, **kwargs)
        self.claims_won += int(outcome.won)
        return outcome

    def record_terminal(self, *args: Any, **kwargs: Any) -> Any:
        self.call_counts["record_terminal"] += 1
        time.sleep(self._sleep_duration)
        return super().record_terminal(*args, **kwargs)


async def _largest_loop_gap(work: Coroutine[Any, Any, object]) -> float:
    """The longest the loop went without running a second coroutine."""
    loop = asyncio.get_running_loop()
    task = asyncio.ensure_future(work)
    largest, last = 0.0, loop.time()
    while not task.done():
        await asyncio.sleep(0.05)
        now = loop.time()
        largest, last = max(largest, now - last), now
    await task
    return largest


def _delivery(
    correlation_id: UUID,
    envelope_id: UUID,
) -> ModelEventEnvelope[object]:
    return ModelEventEnvelope[object](
        envelope_id=envelope_id,
        payload={},
        correlation_id=correlation_id,
        envelope_timestamp=datetime.now(UTC),
        event_type="omnimarket.delegate-skill",
        source_tool="omn28298-test",
    )


def _request(
    correlation_id: UUID,
    *,
    prompt: str = "Write pytest unit tests for normalize_status.",
) -> ModelDelegateSkillRequest:
    return ModelDelegateSkillRequest(
        prompt=prompt,
        task_type="test",
        source="codex",
        correlation_id=correlation_id,
    )


def _as_port(port: _RecordingPort) -> ProtocolDelegationDispatchPort:
    return cast(ProtocolDelegationDispatchPort, port)


async def test_claim_store_does_not_block_the_loop(tmp_path: Any) -> None:
    """Each of the three store calls sleeps 2.0 s; the event loop must stay responsive."""
    database = SqliteDatabaseAdapter(tmp_path / "claims.sqlite")
    slow_port = _SlowClaimPort(database, sleep_duration=2.0)
    dispatch_port = _RecordingPort()

    handler = HandlerDelegateSkill(
        dispatch_port=_as_port(dispatch_port),
        idempotency_port=slow_port,
    )

    correlation_id = uuid4()
    envelope_id = uuid4()
    request = _request(correlation_id)
    delivery = _delivery(correlation_id, envelope_id)

    async def run_handler() -> None:
        with bind_dispatch_envelope(delivery):
            await handler.handle(request)

    largest_gap = await _largest_loop_gap(run_handler())

    assert largest_gap < 1.0, (
        f"Event loop was blocked for {largest_gap:.2f}s; expected < 1.0s"
    )
    assert slow_port.call_counts["conflicting_delivery"] >= 1
    assert slow_port.call_counts["claim"] >= 1
    assert slow_port.call_counts["record_terminal"] >= 1


async def test_claim_off_loop_stays_single(tmp_path: Any) -> None:
    """One command delivered twice concurrently dispatches exactly once."""
    database = SqliteDatabaseAdapter(tmp_path / "claims.sqlite")
    slow_port = _SlowClaimPort(database, sleep_duration=0.2)
    dispatch_port = _RecordingPort()

    handler = HandlerDelegateSkill(
        dispatch_port=_as_port(dispatch_port),
        idempotency_port=slow_port,
    )

    correlation_id = uuid4()
    envelope_id = uuid4()
    request = _request(correlation_id)
    delivery = _delivery(correlation_id, envelope_id)

    async def one() -> Any:
        with bind_dispatch_envelope(delivery):
            return await handler.handle(request)

    results = await asyncio.gather(one(), one())

    assert threading.get_ident() not in slow_port.claim_threads
    assert slow_port.claims_won == 1
    # The winner answers; the duplicate publishes nothing.
    assert results.count(None) == 1
    assert dispatch_port.dispatches == 1


async def test_claim_off_loop_stays_single_for_a_reused_correlation(
    tmp_path: Any,
) -> None:
    """Two different commands with the same correlation_id dispatch only once."""
    database = SqliteDatabaseAdapter(tmp_path / "claims.sqlite")
    slow_port = _SlowClaimPort(
        database,
        sleep_duration=0.2,
        sleep_after_super=True,
    )
    dispatch_port = _RecordingPort()

    handler = HandlerDelegateSkill(
        dispatch_port=_as_port(dispatch_port),
        idempotency_port=slow_port,
    )

    correlation_id = uuid4()
    request_a = _request(
        correlation_id,
        prompt="Write pytest unit tests for normalize_status.",
    )
    request_b = _request(
        correlation_id,
        prompt="Write pytest unit tests for parse_config.",
    )
    envelope_id_a = uuid4()
    envelope_id_b = uuid4()
    delivery_a = _delivery(correlation_id, envelope_id_a)
    delivery_b = _delivery(correlation_id, envelope_id_b)

    async def one(
        request: ModelDelegateSkillRequest, delivery: ModelEventEnvelope[object]
    ) -> Any:
        with bind_dispatch_envelope(delivery):
            return await handler.handle(request)

    await asyncio.gather(one(request_a, delivery_a), one(request_b, delivery_b))

    assert threading.get_ident() not in slow_port.claim_threads
    assert dispatch_port.dispatches == 1


class _SlowSweepPort:
    """A reaper and recovery store whose every read blocks its caller."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def _block(self, name: str) -> None:
        self.calls.append(name)
        time.sleep(2.0)

    def stalled_claims(self, **_kwargs: Any) -> list[Any]:
        self._block("stalled_claims")
        return []

    def pending_claims(self, **_kwargs: Any) -> list[Any]:
        self._block("pending_claims")
        return []

    def closed_run(self, **_kwargs: Any) -> None:
        self._block("closed_run")


async def test_claim_store_does_not_block_the_loop_of_the_reaper_tick() -> None:
    port = _SlowSweepPort()
    now = datetime.now(UTC)
    tick = ModelRuntimeTick(
        now=now,
        tick_id=uuid4(),
        correlation_id=uuid4(),
        sequence_number=1,
        scheduled_at=now,
        scheduler_id="omn28298-test",
        tick_interval_ms=1000,
    )
    reaper = HandlerDelegationReaper(port=cast(ProtocolDelegationReaperPort, port))

    assert await _largest_loop_gap(reaper.handle(tick)) < 1.0
    assert port.calls == ["stalled_claims"]


async def test_claim_store_does_not_block_the_loop_of_late_result_recovery() -> None:
    port = _SlowSweepPort()
    recovery = HandlerDelegationRecovery(
        port=cast(ProtocolDelegationRecoveryPort, port)
    )
    result = ModelDelegationCompleted(
        correlation_id=uuid4(),
        task_type="document",
        model_used="test-model",
        endpoint_url="http://model.invalid/v1",
        content="late",
        quality_passed=True,
        latency_ms=1,
        fallback_to_claude=False,
    )

    assert await _largest_loop_gap(recovery.handle(result)) < 1.0
    assert port.calls == ["pending_claims", "closed_run"]


async def test_cancel_during_the_claim_still_answers_with_a_shutdown_terminal(
    tmp_path: Any,
) -> None:
    """A shutdown that lands while the claim is in the store must not lose the command."""
    slow_port = _SlowClaimPort(
        SqliteDatabaseAdapter(tmp_path / "claims.sqlite"), sleep_duration=0.3
    )
    handler = HandlerDelegateSkill(
        dispatch_port=_as_port(_RecordingPort()), idempotency_port=slow_port
    )
    correlation_id = uuid4()
    with bind_dispatch_envelope(_delivery(correlation_id, uuid4())):
        task = asyncio.create_task(handler.handle(_request(correlation_id)))
        while slow_port.call_counts["claim"] == 0:
            await asyncio.sleep(0.01)
        task.cancel()
        terminal = await task

    assert terminal is not None
    assert terminal.terminal_failure_cause == (
        EnumDelegationTerminalFailureCause.RUNTIME_SHUTDOWN
    )
    assert slow_port.call_counts["record_terminal"] == 1
