# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A harness pin is refused, or run on a signed-in host, when the runtime holds no sign-in (OMN-28300).

Exemplar: tests/unit/delegation/test_harness_pin_on_injected_port_omn19998.py. Measured on the lab delegation
runtime (2026-12-24): every pin to a Claude harness backend was accepted and then ended ``not_logged_in``.
"""

from __future__ import annotations

import asyncio
import socket
from typing import Any
from unittest.mock import create_autospec
from uuid import uuid4

import pytest
from omnibase_core.models.delegation.wire import EnumDelegationTerminalFailureCause

from omnimarket.enums.enum_harness_rung_refusal import EnumHarnessRungRefusal
from omnimarket.handlers.overlay_store import customer_path_settings
from omnimarket.models.delegation.wire.model_delegate_skill_request import (
    ModelDelegateSkillRequest,
)
from omnimarket.models.model_harness_backend_call import ModelHarnessRungRefusal
from omnimarket.nodes.node_claude_token_pool_effect.handlers.adapter_pool_token_reader import (
    PoolTokenStoreReader,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.handlers.handler_delegate_skill import (
    _response_from_result,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports import (
    port_harness_delegation_dispatch,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_harness_pin_dispatch import (
    HarnessPinDispatchPort,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_runtime_delegation_dispatch import (
    RuntimeDelegationDispatchPort,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_selection import (
    select_delegation_dispatch_port,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers.handler_harness_backend_call import (
    HandlerHarnessBackendCall,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers.handler_harness_delegation import (
    HandlerHarnessDelegation,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers.handler_harness_process_runner import (
    HandlerHarnessProcessRunner,
)
from omnimarket.nodes.node_llm_delegation_call_effect.models.model_harness_backend_call import (
    ModelHarnessBackendCallResult,
)
from tests.unit.delegation.harness_support_omn26219 import (
    AcceptAllGate,
    ListCostSink,
    TierSettings,
    call_request,
    load_overlay,
    open_quota,
)
from tests.unit.delegation.test_harness_execute_producer_omn26220 import (
    HARNESS_COMMAND_TOPIC,
    LoopbackBus,
    accepted,
)
from tests.unit.delegation.test_harness_pin_on_injected_port_omn19998 import (
    InjectedBusPort,
    _call,
)

pytestmark = pytest.mark.unit

# The mid Claude rung, by the id the overlay fixture declares.
BACKEND = next(
    tier.backend_id
    for tier in load_overlay().harness_tiers
    if tier.name == "harness_sonnet"
)
THIS_HOST = "signed-in-host"


class _Environment:
    def environment(self) -> dict[str, str]:
        return {}


class _Store:
    def __init__(self, row: dict[str, Any]) -> None:
        self._row = row

    async def read_current(self, overlay_id: str) -> dict[str, Any] | None:
        if overlay_id != "claude_harness_tiers":
            return None
        return {"document": {"schema_version": 1, "tiers": {BACKEND: self._row}}}


def _declare(monkeypatch: pytest.MonkeyPatch, **declared: Any) -> None:
    row = {"credential_order": ["subscription"], **declared}
    monkeypatch.setattr(
        customer_path_settings,
        "declared_store_from_inputs",
        lambda _overlay_id, _environ: _Store(row),
    )
    monkeypatch.setattr(socket, "gethostname", lambda: f"{THIS_HOST}.lan")


def _no_process(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Any, ...]]:
    started: list[tuple[Any, ...]] = []

    async def spawn(*argv: Any, **_kwargs: Any) -> Any:
        started.append(argv)
        raise OSError("no process may start")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    return started


async def test_harness_pin_without_sign_in_refused_by_the_handler(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    started = _no_process(monkeypatch)
    runner = HandlerHarnessProcessRunner(
        environment=_Environment(),
        agents={},
        settings=TierSettings(
            {
                BACKEND: {
                    "credential_order": ["subscription"],
                    "runtime_signed_in": False,
                }
            }
        ),
    )
    handler = HandlerHarnessBackendCall(
        quota=open_quota(),
        runner=runner,
        gate=AcceptAllGate(),
        cost_sink=ListCostSink(),
        overlay=load_overlay(),
    )

    result = await handler.handle(call_request("document", pinned_backend_id=BACKEND))

    assert started == []
    assert result.status == "refused"
    assert result.attempts == ()
    assert [r.refusals[0].value for r in result.refused_rungs] == ["not_signed_in"]
    terminal = port_harness_delegation_dispatch.terminal_from_result(result)
    assert BACKEND in str(terminal["error_message"])
    assert "runtime_declared_signed_out" in str(terminal["error_message"])


def test_harness_pin_without_sign_in_refused_reaches_the_caller_with_its_cause() -> (
    None
):
    """Measured on the lab runtime (2026-12-25): the refusal broke the response and the caller read a validation error."""
    request_id = uuid4()
    refused = ModelHarnessBackendCallResult(
        request_id=request_id,
        status="refused",
        ok=False,
        refused_rungs=(
            ModelHarnessRungRefusal(
                tier="pinned",
                backend_id=BACKEND,
                refusals=(EnumHarnessRungRefusal.NOT_SIGNED_IN,),
            ),
        ),
        detail=f"backend {BACKEND} has no sign-in here: pool_empty",
    )

    response = _response_from_result(
        ModelDelegateSkillRequest(
            prompt="hi",
            task_type="document",
            source="claude-code",
            correlation_id=request_id,
        ),
        port_harness_delegation_dispatch.terminal_from_result(refused),
        tenant_id=None,
        queue_wait_ms=None,
        execution_duration_ms=1,
        budget_evidence=None,
    )

    assert response.status == "failed"
    assert response.attempts_count == 0
    assert (
        response.terminal_failure_cause
        is EnumDelegationTerminalFailureCause.REFUSED_BEFORE_DISPATCH
    )
    assert BACKEND in response.error_message
    assert "not_signed_in" in response.error_message


async def test_harness_pin_without_sign_in_refused_when_the_pool_store_is_undeclared(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    started = _no_process(monkeypatch)
    no_pool = create_autospec(PoolTokenStoreReader, instance=True)
    no_pool.declared.return_value = False
    runner = HandlerHarnessProcessRunner(
        environment=_Environment(),
        agents={},
        settings=TierSettings({BACKEND: {"credential_order": ["pool"]}}),
        pool=no_pool,
    )
    handler = HandlerHarnessBackendCall(
        quota=open_quota(),
        runner=runner,
        gate=AcceptAllGate(),
        cost_sink=ListCostSink(),
        overlay=load_overlay(),
    )

    result = await handler.handle(call_request("document", pinned_backend_id=BACKEND))

    assert started == []
    assert result.status == "refused"
    assert "pool_store_undeclared" in result.detail


async def test_harness_pin_without_sign_in_refused_before_publish(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    started = _no_process(monkeypatch)
    _declare(monkeypatch, runtime_signed_in=False)
    bus = LoopbackBus(accepted)
    port = HarnessPinDispatchPort(
        inner=InjectedBusPort(bus), event_bus=bus, harness_overlay=load_overlay()
    )

    result = await _call(port, BACKEND)

    assert bus.published == []
    assert started == []
    assert result["status"] == "failed"
    assert BACKEND in str(result["error_message"])
    assert "runtime_declared_signed_out" in str(result["error_message"])


class _HereHarness:
    def __init__(self) -> None:
        self.ran: list[str | None] = []

    async def handle(self, request: Any) -> ModelHarnessBackendCallResult:
        self.ran.append(request.pinned_backend_id)
        return ModelHarnessBackendCallResult(
            request_id=request.request_id,
            status="completed",
            ok=True,
            content="ran on the signed-in host",
        )


def _client(bus: LoopbackBus, here: _HereHarness) -> RuntimeDelegationDispatchPort:
    return RuntimeDelegationDispatchPort(
        event_bus=bus, harness_overlay=load_overlay(), local_harness=here
    )


async def _pin(port: RuntimeDelegationDispatchPort) -> dict[str, object]:
    return await port.dispatch(
        prompt="Summarize the facts.",
        task_type="document",
        correlation_id=uuid4(),
        max_tokens=None,
        source_file_path=None,
        source_session_id=None,
        wait=True,
        execution_timeout_seconds=30,
        terminal_delivery_margin_seconds=5,
        quality_contract_mode="extend",
        acceptance_criteria=(),
        tenant_id="omninode",
        backend_id=BACKEND,
    )


@pytest.mark.parametrize("runtime_signed_in", [False, None])
async def test_harness_pin_prefers_signed_in_host(
    monkeypatch: pytest.MonkeyPatch, runtime_signed_in: bool | None
) -> None:
    _declare(
        monkeypatch,
        runtime_signed_in=runtime_signed_in,
        signed_in_hosts=[THIS_HOST],
    )
    bus = LoopbackBus(accepted)
    here = _HereHarness()

    result = await _pin(_client(bus, here))

    assert bus.published == []
    assert here.ran == [BACKEND]
    assert result["content"] == "ran on the signed-in host"


async def test_harness_pin_prefers_signed_in_host_never_a_signed_out_runtime(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _declare(monkeypatch, runtime_signed_in=False, signed_in_hosts=["another-host"])
    bus = LoopbackBus(accepted)
    here = _HereHarness()

    result = await _pin(_client(bus, here))

    assert bus.published == []
    assert here.ran == []
    assert "another-host" in str(result["error_message"])


async def test_harness_pin_prefers_signed_in_host_else_the_undeclared_runtime(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _declare(monkeypatch, signed_in_hosts=["another-host"])
    bus = LoopbackBus(accepted)
    here = _HereHarness()

    await _pin(_client(bus, here))

    assert [topic for topic, _ in bus.published] == [HARNESS_COMMAND_TOPIC]
    assert here.ran == []


def test_harness_pin_prefers_signed_in_host_is_wired_for_a_broker_bus_client() -> None:
    port = select_delegation_dispatch_port(LoopbackBus(accepted))

    assert isinstance(port, RuntimeDelegationDispatchPort)
    assert isinstance(port._local_harness, HandlerHarnessDelegation)
