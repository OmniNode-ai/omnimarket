# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The delegation bound: contract default, settings override, four failure shapes (OMN-18296)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from omnibase_core.models.delegation.wire import EnumDelegationTerminalFailureCause
from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope
from omnibase_infra.runtime.dispatch_envelope_context import bind_dispatch_envelope
from omnibase_infra.runtime.models.model_runtime_tick import ModelRuntimeTick

from omnimarket.handlers.overlay_store import customer_path_settings
from omnimarket.models.delegation.wire.model_delegate_skill_request import (
    ModelDelegateSkillRequest,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.handlers import (
    handler_delegate_skill,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.handlers.handler_delegation_reaper import (
    HandlerDelegationReaper,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.models import (
    model_handler_execution_budget as budget_module,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.models.model_delegation_reap_context import (
    ModelDelegationReapContext,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_delegation_claim import (
    DelegationClaimPort,
)
from omnimarket.projection.protocol_database import InmemoryDatabaseAdapter

pytestmark = pytest.mark.unit

_OVERRIDE = {"grace_seconds": 90, "max_reaps_per_tick": 25, "scan_interval_seconds": 1}


def _clear_process_config() -> None:
    cached = getattr(budget_module, "process_delegation_reaper_config", None)
    if cached is not None:
        cached.cache_clear()


class _Store:
    def __init__(self, document):
        self._document = document

    async def read_current(self, overlay_id):
        # The store holds the reaper record alone. The claim path also reads the
        # budget records, which this store answers as absent.
        if overlay_id != "delegation_reaper" or self._document is None:
            return None
        return {"document": self._document}


def _declare_store(monkeypatch, document) -> None:
    """Stand in for the store the process's bootstrap declares (none when None)."""
    store = None if document is None else _Store(document)
    monkeypatch.setattr(
        customer_path_settings,
        "declared_store_from_inputs",
        lambda _overlay_id, _environ: store,
    )


@pytest.fixture(autouse=True)
def _no_declared_store(monkeypatch):
    _declare_store(monkeypatch, None)
    _clear_process_config()
    yield
    _clear_process_config()


def _request(**overrides):
    return ModelDelegateSkillRequest(
        prompt="summarise", task_type="test", source="codex", **overrides
    )


def _window_seconds(context) -> float:
    return (context.deadline_at - datetime.now(UTC)).total_seconds()


def _tick(now):
    return ModelRuntimeTick(
        now=now,
        tick_id=uuid4(),
        correlation_id=uuid4(),
        sequence_number=1,
        scheduled_at=now,
        scheduler_id="bound-test",
        tick_interval_ms=1000,
    )


def _claimed(runtime_instance_id=None):
    port = DelegationClaimPort(database=InmemoryDatabaseAdapter())
    delivery_id = uuid4()
    context = ModelDelegationReapContext(
        correlation_id=uuid4(),
        task_type="test",
        tenant_id="omninode",
        ticket_id="OMN-18296",
        caller_lane="test",
        session_id=str(uuid4()),
        provenance=None,
        runtime_instance_id=runtime_instance_id,
        deadline_at=datetime.now(UTC) + timedelta(seconds=300),
    )
    assert port.claim(
        delivery_id=delivery_id,
        correlation_id=context.correlation_id,
        reap_context=context,
    ).won
    return port, delivery_id, context


def test_the_stored_setting_sets_the_deadline_a_new_command_is_claimed_with(
    monkeypatch,
):
    _declare_store(monkeypatch, _OVERRIDE)
    context = handler_delegate_skill._request_reap_context(_request())
    assert context is not None
    assert _window_seconds(context) == pytest.approx(240 + 90, abs=5)


def test_with_no_setting_the_contract_grace_holds():
    context = handler_delegate_skill._request_reap_context(_request())
    assert context is not None
    assert _window_seconds(context) == pytest.approx(240 + 60, abs=5)


def test_the_reaper_scans_with_the_stored_setting(monkeypatch):
    _declare_store(monkeypatch, _OVERRIDE)
    reaper = HandlerDelegationReaper(
        port=DelegationClaimPort(InmemoryDatabaseAdapter())
    )
    assert reaper._config.grace_seconds == 90


def test_the_settings_store_wins_over_the_contract():
    config = budget_module.resolve_delegation_reaper_config(store=_Store(_OVERRIDE))
    assert config.grace_seconds == 90


def test_a_store_with_no_record_leaves_the_contract_default():
    config = budget_module.resolve_delegation_reaper_config(store=_Store(None))
    assert config == budget_module.load_delegation_reaper_config()


def test_a_stored_setting_that_is_not_a_whole_bound_is_refused():
    with pytest.raises(budget_module.NodeOverlayError):
        budget_module.resolve_delegation_reaper_config(
            store=_Store({"grace_seconds": 0})
        )


async def test_no_consumer_a_command_picked_up_after_its_window_fails_typed_without_running():
    class _Port:
        async def dispatch(self, **_kwargs):
            raise AssertionError("nothing may run")

    handler = handler_delegate_skill.HandlerDelegateSkill(
        dispatch_port=_Port(),
        idempotency_port=DelegationClaimPort(InmemoryDatabaseAdapter()),
    )
    request = _request(published_at=datetime.now(UTC) - timedelta(seconds=600))
    with bind_dispatch_envelope(ModelEventEnvelope(payload=request)):
        terminal = await handler.handle(request)
    assert terminal is not None
    assert terminal.status == "failed"
    assert terminal.terminal_failure_cause is (
        EnumDelegationTerminalFailureCause.REFUSED_BEFORE_DISPATCH
    )
    assert "queue_budget_exhausted" in terminal.error_message
    assert terminal.attempts_count == 0


async def test_consumer_dying_midway_fails_typed_as_a_restart():
    port, _, context = _claimed(runtime_instance_id=uuid4())
    output = await HandlerDelegationReaper(port=port).handle(_tick(context.deadline_at))
    assert output is not None
    assert [e.terminal_failure_cause for e in output.events] == [
        EnumDelegationTerminalFailureCause.RUNTIME_SHUTDOWN
    ]


async def test_an_answer_one_second_past_the_bound_cannot_replace_the_timeout():
    port, delivery_id, context = _claimed()
    output = await HandlerDelegationReaper(port=port).handle(
        _tick(context.deadline_at + timedelta(seconds=1))
    )
    assert output is not None
    assert output.events[0].terminal_failure_cause is (
        EnumDelegationTerminalFailureCause.NO_TERMINAL
    )
    late = port.record_terminal(
        delivery_id=delivery_id,
        terminal={
            "cls": "ModelDelegateSkillCompleted",
            "data": {
                "correlation_id": str(context.correlation_id),
                "status": "completed",
            },
        },
    )
    assert late.won is False


async def test_duplicate_delivery_publishes_nothing_and_runs_nothing():
    class _Port:
        async def dispatch(self, **_kwargs):
            raise AssertionError("a duplicate may not run")

    claims = DelegationClaimPort(InmemoryDatabaseAdapter())
    handler = handler_delegate_skill.HandlerDelegateSkill(
        dispatch_port=_Port(), idempotency_port=claims
    )
    request = _request()
    envelope = ModelEventEnvelope(payload=request)
    assert claims.claim(
        delivery_id=envelope.envelope_id, correlation_id=request.correlation_id
    ).won
    with bind_dispatch_envelope(envelope):
        assert await handler.handle(request) is None
