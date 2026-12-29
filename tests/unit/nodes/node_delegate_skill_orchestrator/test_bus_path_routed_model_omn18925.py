# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-18925 AC7: a routed run that ends names its routed model and its cause.

Measured on lab development: runs that were routed, and whose provider call
succeeded, ended ``not routed (timeout)``. Only the in-process port recorded the
routed rung; on the bus path the handler and the port waited for the completed
or failed result alone, so a run that ended without one named no model. These
tests deliver this run's routing decision and no terminal, through both ports a
bus run can take: this package's runtime port, and the ``omnibase_infra`` port
the deployed runtime injects into the handler.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
import yaml
from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope
from omnibase_infra.event_bus.event_bus_inmemory import EventBusInmemory
from omnibase_infra.event_bus.models.model_event_message import ModelEventMessage

from omnimarket.models.delegation.wire.model_delegate_skill_request import (
    ModelDelegateSkillRequest,
)
from omnimarket.models.delegation.wire.model_delegate_skill_response import (
    ModelDelegateSkillResponse,
)
from omnimarket.models.delegation.wire.model_routing_decision import (
    ModelRoutingDecision,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.handlers import (
    handler_delegate_skill,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.handlers.handler_delegate_skill import (
    HandlerDelegateSkill,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_runtime_delegation_dispatch import (
    RuntimeDelegationDispatchPort,
    load_runtime_delegation_dispatch_config,
)
from tests.unit.nodes.node_delegate_skill_orchestrator.test_runtime_dispatch_port import (
    _wired_dispatch_port,
)

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]

_MODEL = "routed-model-a"
_BACKEND = "local-chat-a"
_ORCHESTRATOR_CONTRACT = (
    Path(__file__).resolve().parents[4]
    / "src/omnimarket/nodes/node_delegation_orchestrator/contract.yaml"
)


def _routing_topic() -> str:
    topic = load_runtime_delegation_dispatch_config().topics.routing_decision
    assert topic is not None
    return topic


def _decision(correlation_id: UUID) -> bytes:
    decision = ModelRoutingDecision(
        correlation_id=correlation_id,
        task_type="document",
        selected_model=_MODEL,
        selected_backend_id=uuid4(),
        selected_backend_ref=_BACKEND,
        endpoint_url="http://model-host.invalid:8000/v1",
        cost_tier="low",
        tier_name="local",
        max_context_tokens=32768,
        max_tokens=1024,
        system_prompt="Answer the request.",
        rationale="first rung",
    )
    envelope = ModelEventEnvelope[ModelRoutingDecision](
        payload=decision,
        correlation_id=correlation_id,
        envelope_timestamp=datetime.now(UTC),
        event_type="omnibase-infra.routing-decision",
    )
    return envelope.model_dump_json().encode("utf-8")


class _RoutingOnlyBus:
    """A bus on which the run is routed and then no terminal ever arrives."""

    def __init__(self, *, routed_run: UUID | None = None) -> None:
        self._routed_run = routed_run
        self.published = asyncio.Event()
        self.routing_readers: list[Callable[[object], Awaitable[None]]] = []
        self.open_routing_reads = 0
        self.group_topics: list[str] = []

    async def start(self) -> None:
        return None

    async def close(self) -> None:
        return None

    async def publish(
        self, _topic: str, _key: object, value: bytes, *_: object
    ) -> None:
        body = json.loads(value)
        run = self._routed_run or UUID(str(body["correlation_id"]))
        for reader in list(self.routing_readers):
            await reader(SimpleNamespace(value=_decision(run)))
        self.published.set()

    async def subscribe(
        self, topic: str, *_args: object, **_kwargs: object
    ) -> Callable[[], Awaitable[None]]:
        self.group_topics.append(topic)

        async def unsubscribe() -> None:
            return None

        return unsubscribe

    async def subscribe_ungrouped(
        self, topic: str, on_message: Callable[[object], Awaitable[None]]
    ) -> Callable[[], Awaitable[None]]:
        assert topic == _routing_topic()
        self.routing_readers.append(on_message)
        self.open_routing_reads += 1

        async def leave() -> None:
            self.open_routing_reads -= 1
            self.routing_readers.remove(on_message)

        return leave


def _budget(monkeypatch: pytest.MonkeyPatch, seconds: int) -> None:
    monkeypatch.setattr(
        handler_delegate_skill,
        "resolve_task_class_execution_budget",
        lambda _task_type: SimpleNamespace(
            task_class_timeout_ceiling_seconds=seconds,
            terminal_delivery_margin_seconds=1,
        ),
    )


def _request() -> ModelDelegateSkillRequest:
    return ModelDelegateSkillRequest(
        prompt="Summarize the supplied facts.",
        task_type="document",
        source="claude-code",
        correlation_id=uuid4(),
    )


def _port(bus: _RoutingOnlyBus, *, wait: int) -> RuntimeDelegationDispatchPort:
    return RuntimeDelegationDispatchPort(
        event_bus=bus,
        config=load_runtime_delegation_dispatch_config().model_copy(
            update={"wait_timeout_seconds": wait}
        ),
    )


def _assert_names_the_routed_model(terminal: ModelDelegateSkillResponse) -> None:
    assert terminal.status == "timeout"
    assert terminal.terminal_failure_cause == "timeout"
    assert terminal.model_name == _MODEL
    assert terminal.provider == _BACKEND


async def test_the_routing_topic_is_the_one_the_orchestrator_declares() -> None:
    contract = yaml.safe_load(_ORCHESTRATOR_CONTRACT.read_text(encoding="utf-8"))
    declared = {
        entry["topic"]
        for entry in contract["handler_routing"]["handlers"]
        if entry.get("operation") == "delegation.orchestrate.routing"
    }

    assert declared == {_routing_topic()}


async def test_the_ports_own_wait_timeout_names_the_routed_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _budget(monkeypatch, 30)
    bus = _RoutingOnlyBus()
    handler = HandlerDelegateSkill(dispatch_port=_port(bus, wait=1))

    terminal = await asyncio.wait_for(handler.handle(_request()), timeout=20)

    _assert_names_the_routed_model(terminal)
    assert "stage=terminal_wait" in terminal.error_message
    assert bus.open_routing_reads == 0
    assert _routing_topic() not in bus.group_topics, "joined a group"


async def test_the_handler_budget_expiry_names_the_routed_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _budget(monkeypatch, 1)
    bus = _RoutingOnlyBus()
    handler = HandlerDelegateSkill(dispatch_port=_port(bus, wait=30))

    terminal = await asyncio.wait_for(handler.handle(_request()), timeout=20)

    _assert_names_the_routed_model(terminal)
    assert "handler execution budget" in terminal.error_message
    assert bus.open_routing_reads == 0


async def test_a_runtime_stop_after_routing_names_the_routed_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _budget(monkeypatch, 30)
    bus = _RoutingOnlyBus()
    handler = HandlerDelegateSkill(dispatch_port=_port(bus, wait=30))

    run = asyncio.ensure_future(handler.handle(_request()))
    await asyncio.wait_for(bus.published.wait(), timeout=20)
    await asyncio.sleep(0.05)
    run.cancel()
    terminal = await asyncio.wait_for(run, timeout=20)

    assert terminal.terminal_failure_cause == "runtime_shutdown"
    assert terminal.model_name == _MODEL
    assert terminal.provider == _BACKEND


async def test_another_runs_routing_decision_names_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _budget(monkeypatch, 30)
    bus = _RoutingOnlyBus(routed_run=uuid4())
    handler = HandlerDelegateSkill(dispatch_port=_port(bus, wait=1))

    terminal = await asyncio.wait_for(handler.handle(_request()), timeout=20)

    assert terminal.status == "timeout"
    assert terminal.model_name == ""


@pytest.mark.parametrize("budget_seconds", [1, 20])
async def test_the_injected_deployed_port_names_the_routed_model(
    monkeypatch: pytest.MonkeyPatch, budget_seconds: int
) -> None:
    _budget(monkeypatch, budget_seconds)
    bus = EventBusInmemory(environment="test", group="routed-model-18925")
    await bus.start()
    request = _request()
    config = load_runtime_delegation_dispatch_config()

    async def on_command(_message: ModelEventMessage) -> None:
        await bus.publish(_routing_topic(), None, _decision(request.correlation_id))

    await bus.subscribe(config.topics.command, None, on_command, group_id="consumer")
    monkeypatch.setenv("ONEX_ACTIVE_RUNTIME_PACKAGES", "omnimarket")
    try:
        port = _wired_dispatch_port(bus)
        # A running runtime has read its routes; a cold read can outlast the budget.
        await port._resolved_routes()
        handler = HandlerDelegateSkill(dispatch_port=port)
        terminal = await asyncio.wait_for(handler.handle(request), timeout=30)
    finally:
        await bus.close()

    _assert_names_the_routed_model(terminal)
