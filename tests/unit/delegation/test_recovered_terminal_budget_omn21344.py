# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-21344 AC2: a run closed after a restart records its limit and the source.

The delegation reaper and the recovery handler build the terminal of a run
whose waiter is gone, from the context stored at first claim. That context
carried neither the budget nor its source, so those terminals recorded no
limit. The budget evidence also named a ``packaged`` ceiling for a run whose
ceiling came from a site overlay.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import yaml
from omnibase_core.enums.enum_delegation_ceiling_source import (
    EnumDelegationCeilingSource,
)
from omnibase_core.models.delegation.wire import ModelDelegationCompleted
from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope
from omnibase_infra.runtime.dispatch_envelope_context import bind_dispatch_envelope
from omnibase_infra.runtime.models.model_runtime_tick import ModelRuntimeTick

from omnimarket.handlers.execution_budget_overlay import EXECUTION_BUDGET_OVERLAY_ID
from omnimarket.handlers.node_overlay_reader import OVERLAY_ROOTS_ENV
from omnimarket.models.delegation.wire.model_delegate_skill_request import (
    ModelDelegateSkillRequest,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.handlers import (
    handler_delegation_reaper,
    handler_delegation_recovery,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.handlers.handler_delegate_skill import (
    HandlerDelegateSkill,
    _request_reap_context,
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
    DelegationClaimPort,
)
from omnimarket.projection.sqlite_database import SqliteDatabaseAdapter

pytestmark = pytest.mark.unit

TASK_CLASS = "document"
CEILING_S = 600


@pytest.fixture
def overlay(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    path = tmp_path / EXECUTION_BUDGET_OVERLAY_ID / "overlay.yaml"
    path.parent.mkdir(parents=True)
    entry = {"task_class_timeout_ceiling_seconds": CEILING_S}
    path.write_text(
        yaml.safe_dump({"execution_budgets": {TASK_CLASS: entry}}), encoding="utf-8"
    )
    monkeypatch.setenv(OVERLAY_ROOTS_ENV, str(tmp_path))
    return f"overlay:{path}#execution_budgets.{TASK_CLASS}"


class _RuntimeKilled(BaseException):
    """A process loss cannot execute the graceful CancelledError branch."""


class _KilledDispatch:
    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.kill = asyncio.Event()

    async def dispatch(self, **_kwargs: Any) -> dict[str, object]:
        self.started.set()
        await self.kill.wait()
        raise _RuntimeKilled


def _request(timeout_seconds: int | None = None) -> ModelDelegateSkillRequest:
    return ModelDelegateSkillRequest(
        prompt="the original prompt",
        task_type=TASK_CLASS,
        source="codex",
        correlation_id=uuid4(),
        tenant_id="test-tenant",
        requested_timeout_seconds=timeout_seconds,
    )


async def _restarted_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_path = tmp_path / "claims.sqlite"
    dispatch = _KilledDispatch()
    handler = HandlerDelegateSkill(
        dispatch_port=dispatch,
        idempotency_port=DelegationClaimPort(database=SqliteDatabaseAdapter(db_path)),
    )
    request = _request()
    delivery_id = uuid4()
    envelope = ModelEventEnvelope[object](
        envelope_id=delivery_id, payload={}, correlation_id=request.correlation_id
    )
    with bind_dispatch_envelope(envelope):
        task = asyncio.create_task(handler.handle(request))
    await asyncio.wait_for(dispatch.started.wait(), timeout=5)
    dispatch.kill.set()
    with pytest.raises(_RuntimeKilled):
        await task
    port = DelegationClaimPort(database=SqliteDatabaseAdapter(db_path))
    (claim,) = port.pending_claims(correlation_id=request.correlation_id)
    for module in (handler_delegation_reaper, handler_delegation_recovery):
        monkeypatch.setattr(module, "DELEGATION_RUNTIME_INSTANCE_ID", uuid4())
    return port, request, delivery_id, claim.context


@pytest.mark.asyncio
async def test_a_reaped_run_records_its_limit_and_the_overlay_source(
    overlay: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    port, _, _, context = await _restarted_run(tmp_path, monkeypatch)
    reaper = HandlerDelegationReaper(
        port=port,
        config=ModelDelegationReaperConfig(
            losing_claim_poll_seconds=0.5,
            grace_seconds=60,
            max_reaps_per_tick=5,
            scan_interval_seconds=1,
        ),
    )
    now = context.deadline_at + timedelta(seconds=1)
    output = await reaper.handle(
        ModelRuntimeTick(
            now=now,
            tick_id=uuid4(),
            correlation_id=uuid4(),
            sequence_number=1,
            scheduled_at=now,
            scheduler_id="budget-test",
            tick_interval_ms=1000,
        )
    )

    assert output is not None
    (terminal,) = output.events
    assert terminal.budget_source == overlay
    assert terminal.budget_evidence is not None
    assert terminal.budget_evidence.task_class_timeout_ceiling_seconds == CEILING_S
    assert (
        terminal.budget_evidence.ceiling_source is EnumDelegationCeilingSource.OVERLAY
    )


@pytest.mark.asyncio
async def test_a_recovered_answer_records_its_limit_and_the_overlay_source(
    overlay: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    port, request, delivery_id, _ = await _restarted_run(tmp_path, monkeypatch)
    result = ModelDelegationCompleted(
        correlation_id=request.correlation_id,
        task_type=request.task_type,
        model_used="test-model",
        endpoint_url="http://test.invalid",
        content="the late answer",
        quality_passed=True,
        latency_ms=10,
        fallback_to_claude=False,
        failure_reason="",
        tenant_id=request.tenant_id,
    )
    with bind_dispatch_envelope(
        ModelEventEnvelope[object](
            envelope_id=delivery_id,
            payload={},
            correlation_id=request.correlation_id,
        )
    ):
        terminal = await HandlerDelegationRecovery(port=port).handle(result)

    assert terminal is not None
    assert terminal.budget_source == overlay
    assert terminal.budget_evidence is not None
    assert terminal.budget_evidence.execution_timeout_seconds == CEILING_S


def test_an_overlay_ceiling_is_not_reported_as_packaged(overlay: str) -> None:
    context = _request_reap_context(_request(300))

    assert context is not None
    assert context.budget_evidence is not None
    assert context.budget_evidence.execution_timeout_seconds == 300
    assert context.budget_evidence.ceiling_overlay_ref == overlay


def test_a_request_over_the_ceiling_stores_the_source_and_no_evidence(
    overlay: str,
) -> None:
    context = _request_reap_context(_request(CEILING_S + 1))

    assert context is not None
    assert context.budget_source == overlay
    assert context.budget_evidence is None


def test_a_context_stored_before_the_budget_fields_still_loads(overlay: str) -> None:
    context = _request_reap_context(_request())
    assert context is not None
    stored = context.model_dump(
        mode="json", exclude={"budget_evidence", "budget_source"}
    )

    loaded = ModelDelegationReapContext.model_validate(stored)

    assert loaded.budget_evidence is None
    assert loaded.budget_source is None
