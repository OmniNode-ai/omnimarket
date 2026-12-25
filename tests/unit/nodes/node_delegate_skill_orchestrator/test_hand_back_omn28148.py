# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28148: a run a runtime stop interrupts is taken up again, not ended.

Measured on the lab development lane over 24 hours to 2026-12-24T20:48Z: 58
delegation runs ended ``runtime_shutdown`` after a rollout stopped their
runtime, and none of them was run again.

The claim store here is the real one over SQLite, the file standing for the
store both processes read. The workflow stand-in lives outside either process,
as the delegation workflow's own state does: it makes one model call per
correlation and absorbs a repeated request.

Whether the installed bus delivers a cancelled delivery again is stood in
through ``sys.modules``, so every case reads the same whatever bus the test
environment has installed.
"""

from __future__ import annotations

import asyncio
import sys
from datetime import datetime, timedelta
from pathlib import Path
from types import ModuleType
from typing import Any
from uuid import UUID, uuid4

import pytest
from omnibase_core.models.delegation.wire import ModelDelegationCompleted
from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope
from omnibase_infra.runtime.dispatch_envelope_context import bind_dispatch_envelope
from omnibase_infra.runtime.models.model_runtime_tick import ModelRuntimeTick

from omnimarket.models.delegation.wire.model_delegate_skill_request import (
    ModelDelegateSkillRequest,
)
from omnimarket.models.delegation.wire.model_delegate_skill_response import (
    ModelDelegateSkillCompleted,
    ModelDelegateSkillFailed,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.handlers import (
    handler_delegation_reaper,
    handler_delegation_recovery,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.handlers.handler_delegate_skill import (
    HandlerDelegateSkill,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.handlers.handler_delegation_reaper import (
    HandlerDelegationReaper,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.handlers.handler_delegation_recovery import (
    HandlerDelegationRecovery,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.models.model_delegation_reap_context import (
    ModelDelegationReapContext,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.models.model_handler_execution_budget import (
    ModelDelegationReaperConfig,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_delegation_claim import (
    CLAIMS_TABLE,
    DelegationClaimPort,
)
from omnimarket.projection.sqlite_database import SqliteDatabaseAdapter

pytestmark = pytest.mark.unit

# The bus module that delivers a cancelled delivery again (omnibase_infra#6923).
_SETTLER = "omnibase_infra.models.event_bus.model_failed_delivery_settler"


@pytest.fixture(autouse=True)
def _bus_that_delivers_again(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, _SETTLER, ModuleType(_SETTLER))


class _Workflow:
    """The delegation workflow: its state outlives the runtime that asked."""

    def __init__(self) -> None:
        self.requests: dict[UUID, int] = {}
        self.model_calls: dict[UUID, int] = {}
        self.budgets: dict[UUID, list[int]] = {}
        self.answer = asyncio.Event()

    async def dispatch(self, **kwargs: Any) -> dict[str, object]:
        correlation_id = kwargs["correlation_id"]
        if correlation_id not in self.requests:
            self.model_calls[correlation_id] = 1
        self.requests[correlation_id] = self.requests.get(correlation_id, 0) + 1
        self.budgets.setdefault(correlation_id, []).append(
            kwargs["execution_timeout_seconds"]
        )
        await self.answer.wait()
        return {
            "status": "completed",
            "content": "the one answer",
            "model_name": "test-model",
            "quality_gate_passed": True,
        }


def _claims(path: Path, *, survives_process: bool = True) -> DelegationClaimPort:
    port = DelegationClaimPort(database=SqliteDatabaseAdapter(path))
    port.survives_process = survives_process
    return port


def _request() -> ModelDelegateSkillRequest:
    return ModelDelegateSkillRequest(
        prompt="write a long essay",
        task_type="document",
        source="claude-code",
        correlation_id=uuid4(),
        tenant_id="test-tenant",
    )


def _deliver(
    handler: HandlerDelegateSkill,
    request: ModelDelegateSkillRequest,
    delivery_id: UUID,
) -> asyncio.Task[Any]:
    with bind_dispatch_envelope(
        ModelEventEnvelope[object](
            envelope_id=delivery_id,
            payload={},
            correlation_id=request.correlation_id,
        )
    ):
        return asyncio.create_task(handler.handle(request))


async def _until(predicate: Any) -> None:
    async def _wait() -> None:
        while not predicate():
            await asyncio.sleep(0.01)

    # A hang bound, not a speed check: twelve claims on a loaded runner take over 10 s.
    await asyncio.wait_for(_wait(), timeout=45)


async def _stop_mid_run(
    tmp_path: Path, workflow: _Workflow, *, survives_process: bool = True
) -> tuple[ModelDelegateSkillRequest, UUID, asyncio.Task[Any]]:
    """One run in flight on a first runtime, which is then told to stop."""
    request, delivery_id = _request(), uuid4()
    handler = HandlerDelegateSkill(
        dispatch_port=workflow,
        idempotency_port=_claims(
            tmp_path / "claims.sqlite", survives_process=survives_process
        ),
    )
    task = _deliver(handler, request, delivery_id)
    await _until(lambda: request.correlation_id in workflow.requests)
    await asyncio.sleep(1.1)
    task.cancel()
    await asyncio.wait([task], timeout=10)
    return request, delivery_id, task


def _next_runtime(
    tmp_path: Path, workflow: _Workflow, monkeypatch: pytest.MonkeyPatch
) -> tuple[HandlerDelegateSkill, DelegationClaimPort]:
    instance = uuid4()
    for module in (handler_delegation_reaper, handler_delegation_recovery):
        monkeypatch.setattr(module, "DELEGATION_RUNTIME_INSTANCE_ID", instance)
    port = _claims(tmp_path / "claims.sqlite")
    return HandlerDelegateSkill(dispatch_port=workflow, idempotency_port=port), port


@pytest.mark.asyncio
async def test_the_next_runtime_finishes_an_interrupted_run_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workflow = _Workflow()
    request, delivery_id, first = await _stop_mid_run(tmp_path, workflow)
    # The cancellation escapes, so the bus keeps the record and nothing is
    # published for it.
    assert first.cancelled()

    handler, port = _next_runtime(tmp_path, workflow, monkeypatch)
    second = _deliver(handler, request, delivery_id)
    await _until(lambda: workflow.requests[request.correlation_id] == 2)
    workflow.answer.set()
    terminal = await second

    assert isinstance(terminal, ModelDelegateSkillCompleted)
    assert terminal.correlation_id == request.correlation_id
    assert terminal.command_id == delivery_id
    assert workflow.model_calls[request.correlation_id] == 1
    # What the run had already used comes out of its own window.
    original, resumed = workflow.budgets[request.correlation_id]
    assert resumed < original
    assert terminal.execution_duration_ms is not None
    assert terminal.execution_duration_ms >= 1000
    assert (
        port.hand_backs(delivery_id=delivery_id, correlation_id=request.correlation_id)
        == 1
    )


@pytest.mark.asyncio
async def test_twelve_runs_in_flight_at_a_stop_all_finish_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workflow = _Workflow()
    handler = HandlerDelegateSkill(
        dispatch_port=workflow, idempotency_port=_claims(tmp_path / "claims.sqlite")
    )
    commands = [(_request(), uuid4()) for _ in range(12)]
    first = [_deliver(handler, request, delivery) for request, delivery in commands]
    await _until(lambda: len(workflow.requests) == 12)
    for task in first:
        task.cancel()
    await asyncio.wait(first, timeout=10)
    assert [task.cancelled() for task in first] == [True] * 12

    handler, _ = _next_runtime(tmp_path, workflow, monkeypatch)
    second = [_deliver(handler, request, delivery) for request, delivery in commands]
    workflow.answer.set()
    terminals = await asyncio.gather(*second)

    assert [type(t) for t in terminals] == [ModelDelegateSkillCompleted] * 12
    assert sorted(workflow.model_calls.values()) == [1] * 12


@pytest.mark.asyncio
async def test_only_one_of_two_redeliveries_takes_the_run_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workflow = _Workflow()
    request, delivery_id, _ = await _stop_mid_run(tmp_path, workflow)

    handler, _port = _next_runtime(tmp_path, workflow, monkeypatch)
    one = _deliver(handler, request, delivery_id)
    two = _deliver(handler, request, delivery_id)
    await _until(lambda: workflow.requests[request.correlation_id] >= 2)
    workflow.answer.set()
    answers = [t for t in await asyncio.gather(one, two) if t is not None]

    assert len(answers) == 1
    assert workflow.requests[request.correlation_id] == 2


@pytest.mark.asyncio
async def test_an_answer_recovered_first_is_not_answered_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workflow = _Workflow()
    request, delivery_id, _ = await _stop_mid_run(tmp_path, workflow)
    handler, port = _next_runtime(tmp_path, workflow, monkeypatch)

    result = ModelDelegationCompleted(
        correlation_id=request.correlation_id,
        task_type=request.task_type,
        model_used="test-model",
        endpoint_url="http://test.invalid",
        content="the one answer",
        quality_passed=True,
        latency_ms=10,
        fallback_to_claude=False,
        failure_reason="",
        tenant_id=request.tenant_id,
    )
    with bind_dispatch_envelope(
        ModelEventEnvelope[object](
            payload=result,
            correlation_id=request.correlation_id,
            parent_envelope_id=uuid4(),
        )
    ):
        recovered = await HandlerDelegationRecovery(port=port).handle(result)
    assert isinstance(recovered, ModelDelegateSkillCompleted)

    assert await _deliver(handler, request, delivery_id) is None
    assert workflow.requests[request.correlation_id] == 1


@pytest.mark.asyncio
async def test_the_reaper_waits_for_the_next_runtime_then_names_the_stops(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workflow = _Workflow()
    request, delivery_id, _ = await _stop_mid_run(tmp_path, workflow)
    _handler, port = _next_runtime(tmp_path, workflow, monkeypatch)
    ((_, raw),) = [
        (row["delivery_id"], row["terminal_json"])
        for row in SqliteDatabaseAdapter(tmp_path / "claims.sqlite").query(
            CLAIMS_TABLE, {"delivery_id": f"reap:{delivery_id}"}
        )
    ]
    first_deadline = ModelDelegationReapContext.model_validate_json(
        str(raw)
    ).deadline_at
    (claim,) = port.pending_claims(correlation_id=request.correlation_id)
    assert claim.hand_backs == 1
    # The first claim's window, measured again from the hand-back 1.1 s later.
    assert claim.context.deadline_at >= first_deadline + timedelta(seconds=1)

    reaper = HandlerDelegationReaper(
        port=port,
        config=ModelDelegationReaperConfig(
            losing_claim_poll_seconds=0.5,
            grace_seconds=60,
            max_reaps_per_tick=25,
            scan_interval_seconds=1,
        ),
    )

    def _tick(now: datetime) -> ModelRuntimeTick:
        return ModelRuntimeTick(
            now=now,
            tick_id=uuid4(),
            correlation_id=uuid4(),
            sequence_number=1,
            scheduled_at=now,
            scheduler_id="hand-back-test",
            tick_interval_ms=1000,
        )

    # Past the bound the stopped runtime set: the run is still waited for.
    assert (
        await reaper.handle(_tick(first_deadline + timedelta(milliseconds=500))) is None
    )
    output = await reaper.handle(
        _tick(claim.context.deadline_at + timedelta(seconds=2))
    )
    assert output is not None
    (terminal,) = output.events
    assert isinstance(terminal, ModelDelegateSkillFailed)
    assert terminal.terminal_failure_cause is not None
    assert terminal.terminal_failure_cause.value == "runtime_shutdown"
    assert "handed this run back 1 time(s)" in str(terminal.error_message)


@pytest.mark.asyncio
async def test_a_claim_store_inside_the_runtime_keeps_the_typed_ending(
    tmp_path: Path,
) -> None:
    """A store that dies with the runtime cannot hand anything on."""
    _sent, _delivery, task = await _stop_mid_run(
        tmp_path, _Workflow(), survives_process=False
    )
    terminal = task.result()
    assert isinstance(terminal, ModelDelegateSkillFailed)
    assert terminal.terminal_failure_cause is not None
    assert terminal.terminal_failure_cause.value == "runtime_shutdown"


@pytest.mark.asyncio
async def test_a_bus_that_drops_a_cancelled_delivery_keeps_the_typed_ending(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Handed back on such a bus, a run would get no terminal at all."""
    monkeypatch.setitem(sys.modules, _SETTLER, None)
    request, delivery_id, task = await _stop_mid_run(tmp_path, _Workflow())
    assert not task.cancelled()
    terminal = task.result()
    assert isinstance(terminal, ModelDelegateSkillFailed)
    assert terminal.terminal_failure_cause is not None
    assert terminal.terminal_failure_cause.value == "runtime_shutdown"
    port = _claims(tmp_path / "claims.sqlite")
    assert (
        port.hand_backs(delivery_id=delivery_id, correlation_id=request.correlation_id)
        == 0
    )
