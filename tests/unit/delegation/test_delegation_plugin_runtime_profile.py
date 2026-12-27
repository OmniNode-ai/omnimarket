# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Runtime-profile ownership tests for delegation plugin consumers."""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
import yaml
from omnibase_core.event_bus.event_bus_inmemory import EventBusInmemory
from omnibase_infra.enums import EnumDispatchStatus
from omnibase_infra.models.dispatch.model_dispatch_result import ModelDispatchResult
from omnibase_infra.models.model_node_identity import ModelNodeIdentity
from omnibase_infra.runtime.event_bus_subcontract_wiring import (
    load_event_bus_subcontract,
    load_published_events_map,
)
from omnibase_infra.runtime.models import ModelDomainPluginConfig

from omnimarket.nodes.node_delegation_orchestrator.contract_topics import (
    TOPIC_ID_DELEGATION_COMPLETED as TOPIC_DELEGATION_COMPLETED,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_delegation_result import (
    ModelDelegationCompleted,
    ModelDelegationResult,
)
from omnimarket.nodes.node_delegation_orchestrator.plugin import (
    _CONTRACT_PATH,
    PluginDelegation,
    _build_delegation_result_applier,
)

from ._dispatch_engine_spy import RecordingDispatchEngine


class _RecordingEventBus:
    def __init__(self) -> None:
        self.published: list[tuple[str, object]] = []

    async def publish_envelope(
        self, *, envelope: object, topic: str, key: bytes | None = None
    ) -> None:
        self.published.append((topic, envelope))


def _plugin_config(runtime_profile: str = "main") -> ModelDomainPluginConfig:
    return ModelDomainPluginConfig(
        container=MagicMock(),
        event_bus=MagicMock(spec=EventBusInmemory),
        correlation_id=uuid4(),
        input_topic="onex.cmd.omnibase-infra.delegation-request.v1",
        output_topic="onex.evt.omnibase-infra.delegation-completed.v1",
        consumer_group="local.runtime_config.delegation-orchestrator.consume.1.0.0",
        dispatch_engine=None,
        runtime_profile=runtime_profile,
    )


@pytest.mark.unit
def test_delegation_contract_has_no_legacy_compatibility_publish_topic() -> None:
    # OMN-13629: the task-delegated.v1 publish topic and its compatibility entry
    # were removed; the terminal collapsed to the canonical pair. OMN-26044 put
    # the block back for llm-call-completed.v1 alone (see
    # test_delegation_orchestrator_discovery_on_dev_packages.py).
    contract = yaml.safe_load(_CONTRACT_PATH.read_text(encoding="utf-8"))

    legacy_topic = (
        "onex.evt.omniclaude.task-delegated.v1"  # onex-topic-allow: negative proof
    )
    assert legacy_topic not in contract.get("compatibility_publish_topics", [])
    assert legacy_topic not in contract["event_bus"]["publish_topics"]


@pytest.mark.unit
@pytest.mark.asyncio
async def test_dispatcher_routes_are_contract_managed() -> None:
    plugin = PluginDelegation()
    config = _plugin_config()
    engine = RecordingDispatchEngine()
    config.dispatch_engine = engine

    result = await plugin.wire_dispatchers(config)

    assert result.success
    assert result.message == "Delegation dispatcher routes are contract-managed"
    assert plugin._dispatcher_wiring_succeeded is True
    # Routes are contract-managed: wire_dispatchers must register nothing on the engine.
    assert engine.dispatcher_calls == []
    assert engine.route_calls == []


@pytest.mark.unit
@pytest.mark.asyncio
async def test_plugin_result_applier_allows_contract_terminal_topics() -> None:
    cid = uuid4()
    bus = _RecordingEventBus()
    subcontract = load_event_bus_subcontract(_CONTRACT_PATH)
    assert subcontract is not None

    applier = _build_delegation_result_applier(
        event_bus=bus,
        output_topic=TOPIC_DELEGATION_COMPLETED,
        published_events_map=load_published_events_map(_CONTRACT_PATH),
        publish_topics=subcontract.publish_topics,
    )
    terminal = ModelDelegationCompleted(
        correlation_id=cid,
        task_type="test",
        model_used="local-coder",
        endpoint_url="http://127.0.0.1:8001",
        content="def test_example():\n    assert True",
        quality_passed=True,
        quality_score=1.0,
        latency_ms=42,
        fallback_to_claude=False,
    )
    # OMN-13629: a delegation terminal is now a SINGLE canonical event — no
    # compat twin in output_events.
    result = ModelDispatchResult(
        status=EnumDispatchStatus.SUCCESS,
        topic="onex.evt.omnibase-infra.quality-gate-result.v1",
        started_at=datetime.now(UTC),
        correlation_id=cid,
        output_events=[terminal],
    )

    await applier.apply(result, cid)

    published_topics = [topic for topic, _envelope in bus.published]
    assert published_topics == [TOPIC_DELEGATION_COMPLETED]
    terminal_payload = bus.published[0][1].payload
    assert isinstance(terminal_payload, ModelDelegationResult)
    assert terminal_payload.content.startswith("def test_example")


@pytest.mark.unit
@pytest.mark.asyncio
async def test_effects_profile_does_not_start_delegation_orchestration_consumers() -> (
    None
):
    plugin = PluginDelegation()
    plugin._handler_wiring_succeeded = True
    plugin._dispatcher_wiring_succeeded = True

    result = await plugin.start_consumers(_plugin_config(runtime_profile="effects"))

    assert result.success
    assert "runtime profile does not own delegation orchestration consumers" in (
        result.message
    )


@pytest.mark.unit
@pytest.mark.asyncio
async def test_main_profile_keeps_delegation_orchestration_consumer_ownership() -> None:
    plugin = PluginDelegation()
    plugin._handler_wiring_succeeded = True
    plugin._dispatcher_wiring_succeeded = True

    result = await plugin.start_consumers(_plugin_config(runtime_profile="main"))

    assert result.success
    assert "dispatch_engine not available" in result.message


@pytest.mark.unit
@pytest.mark.asyncio
async def test_legacy_default_profile_keeps_delegation_orchestration_ownership() -> (
    None
):
    plugin = PluginDelegation()
    plugin._handler_wiring_succeeded = True
    plugin._dispatcher_wiring_succeeded = True

    result = await plugin.start_consumers(_plugin_config(runtime_profile="default"))

    assert result.success
    assert "dispatch_engine not available" in result.message


class _TopicRecordingEventBus(EventBusInmemory):
    """In-memory bus that records the topic of each subscribe call."""

    def __init__(self) -> None:
        super().__init__()
        self.subscribed_topics: list[str] = []

    async def subscribe(self, topic: str, *args: object, **kwargs: object) -> object:
        self.subscribed_topics.append(topic)
        return await super().subscribe(topic, *args, **kwargs)


async def _start_under_selection(
    monkeypatch: pytest.MonkeyPatch, **env: str
) -> tuple[bool, list[str]]:
    for name in (
        "ONEX_RUNTIME_NODE_SELECTION",
        "ONEX_RUNTIME_NODE_EXCLUSION",
        "ONEX_ACTIVE_RUNTIME_PACKAGES",
        "ONEX_RUNTIME_LANE",
    ):
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)

    bus = _TopicRecordingEventBus()
    await bus.start()
    config = _plugin_config()
    config.event_bus = bus
    config.dispatch_engine = RecordingDispatchEngine()
    config.node_identity = ModelNodeIdentity(
        env="local",
        service="omnimarket",
        node_name="runtime_config",
        version="1.0.0",
    )
    config.container.service_registry = None
    plugin = PluginDelegation()
    plugin._handler_wiring_succeeded = True
    plugin._dispatcher_wiring_succeeded = True

    result = await plugin.start_consumers(config)
    await plugin.shutdown(config)
    await bus.close()
    return result.success, bus.subscribed_topics


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "env",
    [
        {"ONEX_RUNTIME_NODE_SELECTION": "node_a,node_b"},
        {"ONEX_RUNTIME_NODE_EXCLUSION": "node_delegation_orchestrator"},
    ],
    ids=["selection_omits_orchestrator", "exclusion_names_orchestrator"],
)
async def test_plugin_selection_without_orchestrator_subscribes_nothing(
    monkeypatch: pytest.MonkeyPatch, env: dict[str, str]
) -> None:
    success, topics = await _start_under_selection(monkeypatch, **env)

    assert success
    assert topics == []


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "env",
    [{}, {"ONEX_RUNTIME_NODE_SELECTION": "node_a,node_delegation_orchestrator"}],
    ids=["selection_unset", "selection_names_orchestrator"],
)
async def test_plugin_selection_with_orchestrator_subscribes_contract_topics(
    monkeypatch: pytest.MonkeyPatch, env: dict[str, str]
) -> None:
    subcontract = load_event_bus_subcontract(_CONTRACT_PATH)
    assert subcontract is not None
    assert subcontract.subscribe_topics

    success, topics = await _start_under_selection(monkeypatch, **env)

    assert success
    assert len(topics) == len(subcontract.subscribe_topics)
