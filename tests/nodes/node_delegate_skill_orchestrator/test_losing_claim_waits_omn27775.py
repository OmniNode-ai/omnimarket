# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27775: the new copy receives a command while the old copy still runs it.

The overlapped order of a runtime replacement: the second delivery arrives
first, the old runtime stops afterwards. A losing claim that acknowledges the
record at once leaves nothing to deliver the handed-back run again. Two handler
instances share one claim store; the workflow stand-in outlives both.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import ModuleType
from typing import Any
from uuid import UUID, uuid4

import pytest
from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope
from omnibase_infra.runtime.dispatch_envelope_context import bind_dispatch_envelope

from omnimarket.models.delegation.wire.model_delegate_skill_request import (
    ModelDelegateSkillRequest,
)
from omnimarket.models.delegation.wire.model_delegate_skill_response import (
    ModelDelegateSkillCompleted,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.handlers.handler_delegate_skill import (
    HandlerDelegateSkill,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_delegation_claim import (
    DelegationClaimPort,
)
from omnimarket.projection.sqlite_database import SqliteDatabaseAdapter

pytestmark = pytest.mark.unit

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

    await asyncio.wait_for(_wait(), timeout=45)


@pytest.mark.asyncio
async def test_losing_claim_no_dispatch_takes_up_a_cancelled_winner(
    tmp_path: Path,
) -> None:
    """When the claim winner is cancelled, the loser picks up the delivery."""
    workflow = _Workflow()
    request = _request()
    delivery_id = uuid4()
    claims_path = tmp_path / "claims.sqlite"

    handler_a = HandlerDelegateSkill(
        dispatch_port=workflow,
        idempotency_port=_claims(claims_path),
    )
    handler_b = HandlerDelegateSkill(
        dispatch_port=workflow,
        idempotency_port=_claims(claims_path),
    )

    task_a = _deliver(handler_a, request, delivery_id)
    await _until(lambda: request.correlation_id in workflow.requests)

    task_b = _deliver(handler_b, request, delivery_id)
    # The store calls run off the event loop, so a short sleep can end before
    # the loser has read its claim. A loser that acknowledges the record ends
    # well inside this wait.
    await asyncio.wait([task_b], timeout=3)
    assert not task_b.done(), "the losing claim let go of a record still running"

    task_a.cancel()
    await asyncio.wait([task_a], timeout=10)

    workflow.answer.set()
    result_b = await asyncio.wait_for(task_b, timeout=30)

    results = [task_a.result() if not task_a.cancelled() else None, result_b]
    non_none = [r for r in results if r is not None]
    assert len(non_none) == 1
    assert isinstance(non_none[0], ModelDelegateSkillCompleted)
    assert workflow.model_calls == {request.correlation_id: 1}


@pytest.mark.asyncio
async def test_losing_claim_no_dispatch_returns_nothing_when_winner_finishes(
    tmp_path: Path,
) -> None:
    """When the claim winner finishes normally, the loser returns None."""
    workflow = _Workflow()
    request = _request()
    delivery_id = uuid4()
    claims_path = tmp_path / "claims.sqlite"

    handler_a = HandlerDelegateSkill(
        dispatch_port=workflow,
        idempotency_port=_claims(claims_path),
    )
    handler_b = HandlerDelegateSkill(
        dispatch_port=workflow,
        idempotency_port=_claims(claims_path),
    )

    task_a = _deliver(handler_a, request, delivery_id)
    await _until(lambda: request.correlation_id in workflow.requests)

    task_b = _deliver(handler_b, request, delivery_id)
    await asyncio.sleep(0.3)

    workflow.answer.set()
    result_a = await asyncio.wait_for(task_a, timeout=30)
    result_b = await asyncio.wait_for(task_b, timeout=30)

    assert isinstance(result_a, ModelDelegateSkillCompleted)
    assert result_b is None
    assert workflow.requests == {request.correlation_id: 1}


@pytest.mark.asyncio
async def test_losing_claim_no_dispatch_after_the_answer_publishes_it_again(
    tmp_path: Path,
) -> None:
    """A delivery after the answer is held: a second publish, never a second run."""
    workflow = _Workflow()
    workflow.answer.set()
    request = _request()
    delivery_id = uuid4()
    claims_path = tmp_path / "claims.sqlite"

    first = await _deliver(
        HandlerDelegateSkill(
            dispatch_port=workflow, idempotency_port=_claims(claims_path)
        ),
        request,
        delivery_id,
    )
    again = await _deliver(
        HandlerDelegateSkill(
            dispatch_port=workflow, idempotency_port=_claims(claims_path)
        ),
        request,
        delivery_id,
    )

    assert isinstance(again, ModelDelegateSkillCompleted)
    assert again.command_id == first.command_id == delivery_id
    assert workflow.requests == {request.correlation_id: 1}
