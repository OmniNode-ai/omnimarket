# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The time budget is a measured setting, and a late answer is kept (OMN-28167)."""

from __future__ import annotations

import asyncio
import math
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
import yaml
from omnibase_core.models.delegation.wire import ModelDelegationCompleted
from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope
from omnibase_infra.runtime.dispatch_envelope_context import bind_dispatch_envelope

from omnimarket.handlers import execution_budget_overlay
from omnimarket.handlers.routing import delegation_limits
from omnimarket.models.delegation.wire.model_delegate_skill_request import (
    ModelDelegateSkillRequest,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.handlers import (
    handler_delegate_skill,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.handlers.handler_delegate_skill import (
    HandlerDelegateSkill,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.handlers.handler_delegation_recovery import (
    HandlerDelegationRecovery,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_delegation_claim import (
    DelegationClaimPort,
)
from omnimarket.projection.protocol_database import InmemoryDatabaseAdapter

pytestmark = pytest.mark.unit


class _NeverAnswersInTime:
    async def dispatch(self, **_kwargs: object) -> dict[str, object]:
        await asyncio.sleep(30)
        return {}


class _AnswersInTime:
    async def dispatch(self, **_kwargs: object) -> dict[str, object]:
        return {"status": "completed", "content": "4", "quality_gate_passed": True}


def _inner_result(correlation_id, content: str = "the late answer"):
    return ModelDelegationCompleted(
        correlation_id=correlation_id,
        task_type="document",
        model_used="test-model",
        endpoint_url="http://model.invalid/v1",
        content=content,
        quality_passed=True,
        latency_ms=424000,
        fallback_to_claude=False,
    )


async def _run(dispatch_port, port: DelegationClaimPort):
    handler = HandlerDelegateSkill(dispatch_port=dispatch_port, idempotency_port=port)
    request = ModelDelegateSkillRequest(
        prompt="what is 2+2", task_type="document", source="claude-code"
    )
    delivery = ModelEventEnvelope[object](
        envelope_id=uuid4(),
        payload={},
        correlation_id=request.correlation_id,
        envelope_timestamp=datetime.now(UTC),
        event_type="omnimarket.delegate-skill",
        source_tool="late-answer-test",
    )
    with bind_dispatch_envelope(delivery):
        terminal = await handler.handle(request)
    return request, terminal


@pytest.fixture
def tiny_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    budget = SimpleNamespace(
        task_class_timeout_ceiling_seconds=1,
        terminal_delivery_margin_seconds=1,
        requested_timeout_grace_seconds=0,
    )
    monkeypatch.setattr(
        handler_delegate_skill,
        "resolve_task_class_execution_budget",
        lambda _task_type: budget,
    )


async def test_an_answer_after_the_budget_is_kept_and_the_run_stays_over_budget(
    tiny_budget: None,
) -> None:
    port = DelegationClaimPort(database=InmemoryDatabaseAdapter())
    request, terminal = await _run(_NeverAnswersInTime(), port)
    assert terminal is not None
    assert terminal.status == "timeout"

    recovery = HandlerDelegationRecovery(port=port)
    # Nothing is published: the run keeps its one over-budget terminal.
    assert await recovery.handle(_inner_result(request.correlation_id)) is None
    # A redelivered inner result does not replace the first kept answer.
    assert await recovery.handle(_inner_result(request.correlation_id, "x")) is None

    kept = port.late_answer(correlation_id=request.correlation_id)
    assert kept is not None
    assert kept.correlation_id == request.correlation_id
    assert kept.content == "the late answer"
    assert kept.model_used == "test-model"
    assert kept.run_status == "timeout"


async def test_an_answer_inside_the_budget_is_not_kept_as_late() -> None:
    port = DelegationClaimPort(database=InmemoryDatabaseAdapter())
    request, terminal = await _run(_AnswersInTime(), port)
    assert terminal is not None
    assert terminal.status == "completed"

    recovery = HandlerDelegationRecovery(port=port)
    assert await recovery.handle(_inner_result(request.correlation_id)) is None
    assert port.late_answer(correlation_id=request.correlation_id) is None


def test_the_default_budget_is_derived_from_the_declared_measurement() -> None:
    declared = yaml.safe_load(
        delegation_limits._CONFIG_PATH.read_text(encoding="utf-8")
    )["delegate_skill"]
    measured = declared["measured_run_times"]
    step = measured["round_up_to_seconds"]
    expected = math.ceil(measured["p999_queue_plus_execution_seconds"] / step) * step

    assert "time_budget_seconds" not in declared
    assert measured["completed_runs"] > 1000
    assert delegation_limits.delegate_skill_time_budget_ms(environ={}) == (
        expected * 1000
    )


class _Store:
    def __init__(self, document: dict[str, object]) -> None:
        self._document = document

    def get(self, *_args: object, **_kwargs: object) -> object:
        return self._document


def test_a_stored_budget_replaces_the_default_and_moves_the_execution_window(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    before = execution_budget_overlay.resolve_execution_budget("document", {}).budget
    stored = delegation_limits.ModelDelegateSkillTimeBudget(time_budget_seconds=600)
    monkeypatch.setattr(
        execution_budget_overlay, "stored_delegate_skill_time_budget", lambda: stored
    )

    after = execution_budget_overlay.resolve_execution_budget("document", {})

    assert after.budget.task_class_timeout_ceiling_seconds == (
        600 - before.terminal_delivery_margin_seconds
    )
    assert "settings_store:delegate_skill_time_budget" in after.source
    largest = execution_budget_overlay.largest_execution_budget({})
    assert largest is not None
    assert largest.budget.task_class_timeout_ceiling_seconds > (
        before.task_class_timeout_ceiling_seconds
    )
