# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28298: the claim store runs off the loop and still claims once.

The claim port writes its store synchronously. Called on the event loop, a slow
disk stopped every other run, the heartbeat and command intake. These drive the
real handlers with a store whose calls block, and pin that the loop keeps
running and that one command, or one reused correlation, still dispatches once.

"The loop keeps running" is proved by order of events, not by the clock: each
store call is held on an event that only a coroutine on the loop releases.
"""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Coroutine
from datetime import UTC, datetime, timedelta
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
    _request_reap_context,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.handlers.handler_delegation_reaper import (
    HandlerDelegationReaper,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.handlers.handler_delegation_recovery import (
    HandlerDelegationRecovery,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_delegation_claim import (
    DelegationClaimPort,
    ModelDelegationReapOutcome,
    ModelDelegationTerminalOutcome,
    ModelStalledDelegationClaim,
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


class _HeldCalls:
    """Holds each store call until a coroutine on the loop releases it."""

    def __init__(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._loop_thread = threading.get_ident()
        self._entered: asyncio.Queue[tuple[str, threading.Event]] = asyncio.Queue()
        self.ran_on_loop: list[str] = []

    def hold(self, name: str) -> None:
        if threading.get_ident() == self._loop_thread:
            # Waiting here would hang the test: the releaser needs this thread.
            self.ran_on_loop.append(name)
            return
        release = threading.Event()
        self._loop.call_soon_threadsafe(self._entered.put_nowait, (name, release))
        release.wait()

    async def release_while_running(
        self, work: Coroutine[Any, Any, object]
    ) -> list[str]:
        """Run ``work``; return the calls a second coroutine released, in order."""
        task = asyncio.ensure_future(work)
        released: list[str] = []
        while True:
            entered = asyncio.ensure_future(self._entered.get())
            await asyncio.wait({task, entered}, return_when=asyncio.FIRST_COMPLETED)
            if not entered.done():
                entered.cancel()
                break
            name, release = entered.result()
            released.append(name)
            release.set()
        await task
        return released


class _SlowClaimPort(DelegationClaimPort):
    """Subclass that delays or holds the three store calls."""

    def __init__(
        self,
        database: SqliteDatabaseAdapter,
        *,
        sleep_duration: float = 0.0,
        sleep_after_super: bool = False,
        held: _HeldCalls | None = None,
    ) -> None:
        super().__init__(database=database)
        self._held = held
        self._sleep_duration = sleep_duration
        self._sleep_after_super = sleep_after_super
        self.claims_won = 0
        self.claim_threads: set[int] = set()
        self.call_counts: dict[str, int] = {
            "conflicting_delivery": 0,
            "claim": 0,
            "record_terminal": 0,
        }

    def _hold(self, name: str) -> None:
        if self._held is not None:
            self._held.hold(name)

    def conflicting_delivery(self, *args: Any, **kwargs: Any) -> Any:
        self.call_counts["conflicting_delivery"] += 1
        self._hold("conflicting_delivery")
        if not self._sleep_after_super:
            time.sleep(self._sleep_duration)
        result = super().conflicting_delivery(*args, **kwargs)
        if self._sleep_after_super:
            time.sleep(self._sleep_duration)
        return result

    def claim(self, *args: Any, **kwargs: Any) -> Any:
        self.call_counts["claim"] += 1
        self.claim_threads.add(threading.get_ident())
        self._hold("claim")
        time.sleep(self._sleep_duration)
        outcome = super().claim(*args, **kwargs)
        self.claims_won += int(outcome.won)
        return outcome

    def record_terminal(self, *args: Any, **kwargs: Any) -> Any:
        self.call_counts["record_terminal"] += 1
        self._hold("record_terminal")
        time.sleep(self._sleep_duration)
        return super().record_terminal(*args, **kwargs)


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
    """Each of the three store calls is held until a second coroutine releases it."""
    database = SqliteDatabaseAdapter(tmp_path / "claims.sqlite")
    held = _HeldCalls()
    slow_port = _SlowClaimPort(database, held=held)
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

    released = await held.release_while_running(run_handler())

    assert held.ran_on_loop == []
    assert released == ["conflicting_delivery", "claim", "record_terminal"]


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

    def __init__(self, held: _HeldCalls) -> None:
        self._held = held
        self.calls: list[str] = []

    def _block(self, name: str) -> None:
        self.calls.append(name)
        self._held.hold(name)

    def stalled_claims(self, **_kwargs: Any) -> list[Any]:
        self._block("stalled_claims")
        return []

    def pending_claims(self, **_kwargs: Any) -> list[Any]:
        self._block("pending_claims")
        return []

    def closed_run(self, **_kwargs: Any) -> None:
        self._block("closed_run")


async def test_claim_store_does_not_block_the_loop_of_the_reaper_tick() -> None:
    held = _HeldCalls()
    port = _SlowSweepPort(held)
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

    released = await held.release_while_running(reaper.handle(tick))

    assert held.ran_on_loop == []
    assert released == port.calls == ["stalled_claims"]


async def test_claim_store_does_not_block_the_loop_of_late_result_recovery() -> None:
    held = _HeldCalls()
    port = _SlowSweepPort(held)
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

    released = await held.release_while_running(recovery.handle(result))

    assert held.ran_on_loop == []
    assert released == port.calls == ["pending_claims", "closed_run"]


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


class _HeldClaimPort(_SlowSweepPort):
    """A sweep store holding one claim, so the calls that write are reached."""

    def __init__(self, held: _HeldCalls, claim: ModelStalledDelegationClaim) -> None:
        super().__init__(held)
        self._claim = claim

    def stalled_claims(self, **_kwargs: Any) -> list[Any]:
        self._block("stalled_claims")
        return [self._claim]

    def pending_claims(self, **_kwargs: Any) -> list[Any]:
        self._block("pending_claims")
        return [self._claim]

    def reap(self, **kwargs: Any) -> ModelDelegationReapOutcome:
        self._block("reap")
        return ModelDelegationReapOutcome(won=True, terminal=kwargs["terminal"])

    def record_terminal(self, **_kwargs: Any) -> ModelDelegationTerminalOutcome:
        self._block("record_terminal")
        return ModelDelegationTerminalOutcome(won=True, held=None)

    def keep_late_answer(self, _answer: Any) -> None:
        self._block("keep_late_answer")


def _held_claim(seconds_left: int) -> ModelStalledDelegationClaim:
    context = _request_reap_context(_request(uuid4()))
    assert context is not None
    now = datetime.now(UTC)
    return ModelStalledDelegationClaim(
        delivery_id=uuid4(),
        claimed_at=now,
        context=context.model_copy(
            update={
                "deadline_at": now + timedelta(seconds=seconds_left),
                "runtime_instance_id": uuid4(),
            }
        ),
    )


async def test_claim_store_does_not_block_the_loop_of_the_reap() -> None:
    held = _HeldCalls()
    port = _HeldClaimPort(held, _held_claim(-1))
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

    released = await held.release_while_running(reaper.handle(tick))

    assert held.ran_on_loop == []
    assert released == port.calls == ["stalled_claims", "reap"]


@pytest.mark.parametrize(
    ("seconds_left", "write"), [(3600, "record_terminal"), (-1, "keep_late_answer")]
)
async def test_claim_store_does_not_block_the_loop_of_a_recovery_write(
    seconds_left: int, write: str
) -> None:
    held = _HeldCalls()
    claim = _held_claim(seconds_left)
    port = _HeldClaimPort(held, claim)
    recovery = HandlerDelegationRecovery(
        port=cast(ProtocolDelegationRecoveryPort, port)
    )
    result = ModelDelegationCompleted(
        correlation_id=claim.context.correlation_id,
        task_type="test",
        model_used="test-model",
        endpoint_url="http://model.invalid/v1",
        content="late",
        quality_passed=True,
        latency_ms=1,
        fallback_to_claude=False,
    )

    released = await held.release_while_running(recovery.handle(result))

    assert held.ran_on_loop == []
    assert released == port.calls == ["pending_claims", write]


class _LosingPort(_SlowClaimPort):
    """Holds the hand-back read too, and answers the claim while it is waited on."""

    def hand_backs(self, **kwargs: Any) -> int:
        self._hold("hand_backs")
        return super().hand_backs(**kwargs)

    def claim(self, *args: Any, **kwargs: Any) -> Any:
        if self.call_counts["claim"] == 2:
            DelegationClaimPort.record_terminal(
                self,
                delivery_id=kwargs["delivery_id"],
                terminal={"cls": "ModelDelegateSkillFailed", "data": {}},
            )
        return super().claim(*args, **kwargs)


# The two tests below pin calls that moved off the loop after the first OMN-28298
# fix. Their names stay outside the AC1 selection, which must pass at that fix.
async def test_hand_back_read_runs_off_the_loop_on_a_duplicate_delivery(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    port = _LosingPort(SqliteDatabaseAdapter(tmp_path / "claims.sqlite"))
    correlation_id = uuid4()
    envelope_id = uuid4()
    request = _request(correlation_id)
    port.claim(
        delivery_id=envelope_id,
        correlation_id=correlation_id,
        reap_context=_request_reap_context(request),
    )
    held = _HeldCalls()
    port._held = held
    handler = HandlerDelegateSkill(
        dispatch_port=_as_port(_RecordingPort()), idempotency_port=port
    )
    monkeypatch.setattr(handler, "_may_hand_back", lambda *_args: True)

    async def run_handler() -> None:
        with bind_dispatch_envelope(_delivery(correlation_id, envelope_id)):
            assert await handler.handle(request) is None

    released = await held.release_while_running(run_handler())

    assert held.ran_on_loop == []
    assert released == ["conflicting_delivery", "claim", "hand_backs", "claim"]


async def test_reap_context_is_built_off_the_loop(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The claim's reap context reads contract files, so it is built off the loop."""
    held = _HeldCalls()

    def build(request: ModelDelegateSkillRequest) -> Any:
        held.hold("reap_context")
        return _request_reap_context(request)

    monkeypatch.setattr(
        f"{HandlerDelegateSkill.__module__}._request_reap_context", build
    )
    handler = HandlerDelegateSkill(
        dispatch_port=_as_port(_RecordingPort()),
        idempotency_port=_SlowClaimPort(
            SqliteDatabaseAdapter(tmp_path / "claims.sqlite")
        ),
    )
    correlation_id = uuid4()

    async def run_handler() -> None:
        with bind_dispatch_envelope(_delivery(correlation_id, uuid4())):
            await handler.handle(_request(correlation_id))

    released = await held.release_while_running(run_handler())

    assert held.ran_on_loop == []
    assert released == ["reap_context"]
