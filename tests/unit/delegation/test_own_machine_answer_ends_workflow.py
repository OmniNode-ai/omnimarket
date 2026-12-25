# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28107: a tenant machine's answer ends the cloud workflow, and nothing else does.

The four delegation contracts are wired into one dispatch engine over the runtime's in-memory bus and the delegation
plugin starts the orchestrator's consumers, as the kernel does. The machine takes its request through the batch pull
door and answers on its tenant's response topic, which is all a real machine can do. The orchestrator's Postgres state
block is the one part of the contracts left out.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
import yaml
from omnibase_core.container import ModelONEXContainer
from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope
from omnibase_core.protocols.event_bus import ProtocolEventBusPublisher
from omnibase_infra.models.model_node_identity import ModelNodeIdentity
from omnibase_infra.runtime.auto_wiring.discovery import discover_contracts_from_paths
from omnibase_infra.runtime.auto_wiring.handler_wiring import wire_from_manifest
from omnibase_infra.runtime.auto_wiring.models import ModelAutoWiringManifest
from omnibase_infra.runtime.message_dispatch_engine import MessageDispatchEngine
from omnibase_infra.runtime.models import ModelDomainPluginConfig

import omnimarket
from omnimarket.handlers.plugin_bus_record_reader import PluginBusRecordReader
from omnimarket.nodes.node_delegation_orchestrator.contract_topics import (
    TOPIC_ID_INFERENCE_REQUEST,
    TOPIC_ID_INFERENCE_RESPONSE,
)
from omnimarket.nodes.node_delegation_orchestrator.plugin import PluginDelegation
from omnimarket.nodes.node_delegation_routing_reducer import routing_intent_decider
from omnimarket.nodes.node_gateway_workflow_terminal_effect.handlers.handler_gateway_workflow_terminal import (
    HandlerGatewayWorkflowTerminal,
)
from omnimarket.nodes.node_gateway_workflow_terminal_effect.models.model_delegation_terminal_envelope import (
    ModelDelegationTerminalEnvelope,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers import (
    handler_inference_intent,
)
from omnimarket.nodes.node_workflow_gateway_effect.handlers.workflow_receipt_render import (
    render_workflow_receipt,
)
from omnimarket.nodes.node_workflow_gateway_effect.models.model_workflow_envelope import (
    ModelWorkflowReceipt,
)
from omnimarket.nodes.node_workflow_gateway_effect.models.model_workflow_store import (
    ModelWorkflowRow,
)
from omnimarket.projection.protocol_database import InmemoryDatabaseAdapter
from omnimarket.routing.tenant_overlay_resolver import TENANT_OVERLAY_TABLE
from tests.nodes.node_gateway_batch_ingest_effect.fakes import T1, T2
from tests.nodes.node_gateway_batch_pull_effect.fakes import (
    Bus,
    door,
    plugin_config,
    pull,
)
from tests.nodes.node_gateway_workflow_terminal_effect.fakes import (
    FakeDeadLetter,
    FakeRow,
    FakeTerminalStore,
)

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("stub_provider_quota_reader")]

MACHINE = "edge-1"
OWN_MODEL = "tenant-own-model"
PROVIDER_URL = "https://provider.test/v1/chat/completions"
ANSWER = "### ANSWER\nParis is the capital of France."
LIMIT_S = 1.5
REQUEST = "onex.cmd.omnibase-infra.delegation-request.v1"  # onex-topic-allow: the door a request enters by
COMPLETED = "onex.evt.omnibase-infra.delegation-completed.v1"  # onex-topic-allow: the terminal a caller reads
FAILED = "onex.evt.omnibase-infra.delegation-failed.v1"  # onex-topic-allow: the terminal a caller reads
NODES = Path(omnimarket.__file__).parent / "nodes"

Reply = Callable[[Bus, dict[str, Any]], Awaitable[None]]


@pytest.fixture(autouse=True)
def _provider_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """The tenant also holds a provider key, so a fallback to the provider would have somewhere to go."""
    db = InmemoryDatabaseAdapter()
    db.upsert(
        TENANT_OVERLAY_TABLE,
        "tenant_id,task_type",
        {
            "tenant_id": T1,
            "task_type": "research",
            "backend_id": "tenant-provider",
            "provider": "fixture-provider",
            "endpoint_url": PROVIDER_URL,
            "model_name": "provider-model-a",
            "secret_ref": "tenant-key-ref",
            "timeout_ms": 30000,
            "max_tokens": 4096,
        },
    )
    monkeypatch.setattr(routing_intent_decider, "resolve_tenant_overlay_db", lambda: db)


def _limit(monkeypatch: pytest.MonkeyPatch, seconds: float) -> None:
    """The call budget the settings store holds for the task class."""
    monkeypatch.setattr(
        handler_inference_intent, "require_call_budget_s", lambda *_a, **_k: seconds
    )


async def _cloud(bus: Bus, tmp_path: Path) -> None:
    """The delegation chain as the hosted runtime wires it."""
    orchestrator = yaml.safe_load(
        (NODES / "node_delegation_orchestrator" / "contract.yaml").read_text()
    )
    orchestrator.pop("state_io")
    local = tmp_path / "node_delegation_orchestrator"
    local.mkdir()
    (local / "contract.yaml").write_text(yaml.safe_dump(orchestrator))
    container = ModelONEXContainer()
    await PluginBusRecordReader().wire_handlers(plugin_config(container, bus.event_bus))
    # As the kernel does (service_kernel, step 4.1).
    publisher: type[object] = ProtocolEventBusPublisher
    assert container.service_registry is not None
    await container.service_registry.register_instance(publisher, bus.event_bus)
    manifest = discover_contracts_from_paths(
        [
            local / "contract.yaml",
            NODES / "node_delegation_routing_reducer" / "contract.yaml",
            NODES / "node_llm_delegation_call_effect" / "contract.yaml",
            NODES / "node_delegation_quality_gate_reducer" / "contract.yaml",
        ]
    )
    assert not manifest.errors
    engine = MessageDispatchEngine()
    await wire_from_manifest(
        ModelAutoWiringManifest(contracts=tuple(manifest.contracts)),
        engine,
        event_bus=bus.event_bus,
        container=container,
        environment="local",
    )
    engine.freeze()
    config = ModelDomainPluginConfig(
        container=container,
        event_bus=bus.event_bus,
        correlation_id=uuid4(),
        input_topic=REQUEST,
        output_topic=COMPLETED,
        consumer_group="delegation",
        dispatch_engine=engine,
        node_identity=ModelNodeIdentity(
            env="local", service="omnimarket", node_name="delegation", version="v1"
        ),
    )
    plugin = PluginDelegation()
    for step in (plugin.wire_handlers, plugin.wire_dispatchers, plugin.start_consumers):
        assert (await step(config)).success


async def _values(bus: Bus, topic: str) -> list[dict[str, Any]]:
    held = await bus.event_bus.get_event_history(1000, topic)
    return [json.loads(item.value) for item in held]


async def _say(
    bus: Bus, asked: dict[str, Any], *, tenant_id: str = T1, **fields: object
) -> None:
    """One response record, as the ingest door writes what a machine of ``tenant_id`` sent."""
    said = {
        "correlation_id": asked["correlation_id"],
        "inference_attempt_id": asked["inference_attempt_id"],
        "content": ANSWER,
        "model_used": OWN_MODEL,
        "prompt_tokens": 120,
        "completion_tokens": 45,
        "total_tokens": 165,
        "route": "own-machine",
        "provider": MACHINE,
        "tenant_id": "a",
        **fields,
    }
    await bus.send(
        tenant_id,
        json.dumps({"payload": said}).encode(),
        to=None,
        topic=TOPIC_ID_INFERENCE_RESPONSE,
    )


async def _delegate(
    bus: Bus, tmp_path: Path, reply: Reply | None
) -> tuple[str, dict[str, Any], float]:
    """Send one request; the terminal topic, the terminal and the seconds it took. ``reply`` is the machine's part."""
    await _cloud(bus, tmp_path)
    correlation_id = uuid4()
    ended: asyncio.Future[tuple[str, dict[str, Any]]] = (
        asyncio.get_running_loop().create_future()
    )

    def collector(topic: str) -> Callable[[Any], Awaitable[None]]:
        async def collect(message: Any) -> None:
            if not ended.done():
                ended.set_result((topic, json.loads(message.value)["payload"]))

        return collect

    for topic in (COMPLETED, FAILED):
        await bus.event_bus.subscribe(
            topic, group_id=f"test-{topic}", on_message=collector(topic)
        )
    started = time.monotonic()
    request = ModelEventEnvelope[object](
        payload={
            "prompt": "Name the capital of France.",
            "task_type": "research",
            "correlation_id": str(correlation_id),
            "max_tokens": 256,
            "emitted_at": datetime.now(UTC).isoformat(),
            "tenant_id": T1,
        },
        correlation_id=correlation_id,
        event_type="omnibase-infra.delegation-request",
        tenant_id=T1,
    )
    published = asyncio.create_task(
        bus.event_bus.publish(REQUEST, None, request.model_dump_json().encode(), None)
    )
    if reply is not None:
        taken = await pull(await door(bus), MACHINE, wait=20)
        assert taken.status == 200
        [record] = taken.values
        await reply(bus, json.loads(record))
    topic, terminal = await asyncio.wait_for(ended, timeout=30)
    await published
    assert terminal["correlation_id"] == str(correlation_id)
    return topic, terminal, time.monotonic() - started


async def _receipt(topic: str, terminal: dict[str, Any]) -> ModelWorkflowReceipt:
    """The receipt a caller reads: the terminal written to the workflow's row, then rendered."""
    row = FakeRow(UUID(T1), UUID(terminal["correlation_id"]))
    await HandlerGatewayWorkflowTerminal(
        FakeTerminalStore([row]), FakeDeadLetter()
    ).handle(ModelDelegationTerminalEnvelope(topic=topic, payload=terminal))
    columns = row.columns
    now = datetime.now(UTC)
    return render_workflow_receipt(
        ModelWorkflowRow(
            workflow_id=row.workflow_id,
            tenant_id=row.tenant_id,
            workflow_type="delegate-skill",
            status=row.status,
            envelope_id=uuid4(),
            correlation_id=row.correlation_id,
            command_topic=REQUEST,
            submitted_at=now,
            updated_at=now,
            terminal_model_used=columns["model_used"],
            terminal_total_tokens=columns["total_tokens"],
            terminal_prompt_tokens=columns["prompt_tokens"],
            terminal_completion_tokens=columns["completion_tokens"],
            terminal_latency_ms=columns["latency_ms"],
            terminal_route=columns["route"],
            terminal_provider=columns["provider"],
            terminal_credential_source=columns["credential_source"],
            result_content=columns["content"],
            terminal_failure_reason=columns["failure_reason"],
        ),
        "test-runner",
    )


async def _bus() -> Bus:
    bus = await Bus().start()
    await bus.session(T1, MACHINE, served_models=(OWN_MODEL,))
    return bus


async def _assert_asked_nobody_else(bus: Bus) -> None:
    """One request in the whole run, for the tenant's machine, and none that names the provider."""
    asked = [v["payload"] for v in await _values(bus, TOPIC_ID_INFERENCE_REQUEST)]
    assert [(a["route"], a["provider"], a["model"]) for a in asked] == [
        ("own-machine", MACHINE, OWN_MODEL)
    ]
    assert PROVIDER_URL not in json.dumps(asked)


async def test_own_machine_answer_ends_workflow(tmp_path: Path) -> None:
    async def reply(bus: Bus, record: dict[str, Any]) -> None:
        # What the machine's own forwarder checks before it lets a request in.
        assert record["metadata"]["tags"] == {
            "source_tenant_id": T1,
            "source_tenant_principal_id": "p",
        }
        assert record["event_type"] == "omnibase-infra.delegation-inference-request"
        assert record["payload"]["model"] == OWN_MODEL
        await _say(bus, record["payload"])

    bus = await _bus()
    topic, terminal, _ = await _delegate(bus, tmp_path, reply)
    assert topic == COMPLETED, terminal.get("failure_reason")
    receipt = await _receipt(topic, terminal)
    assert receipt.status == "completed"
    assert receipt.answering_backend == "customer_local"
    assert receipt.target_runtime_id == MACHINE
    assert receipt.terminal_model_used == OWN_MODEL
    assert (receipt.prompt_tokens, receipt.completion_tokens) == (120, 45)
    assert receipt.credential_source == "none"
    assert receipt.result_content is not None
    assert "Paris" in receipt.result_content
    await _assert_asked_nobody_else(bus)


async def test_own_machine_answer_ends_workflow_dropped_machine_is_named_offline(
    tmp_path: Path,
) -> None:
    async def leave(bus: Bus, _record: dict[str, Any]) -> None:
        await bus.session(T1, MACHINE, "TERMINATED", served_models=(OWN_MODEL,))

    bus = await _bus()
    topic, terminal, took = await _delegate(bus, tmp_path, leave)
    assert topic == FAILED
    assert terminal["failure_reason"] == "own-machine-offline"
    assert took < 10  # long before the call's own time limit
    receipt = await _receipt(topic, terminal)
    assert receipt.answering_backend is None
    await _assert_asked_nobody_else(bus)


async def test_own_machine_answer_ends_workflow_silent_machine_ends_inside_the_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _limit(monkeypatch, LIMIT_S)
    bus = await _bus()
    topic, terminal, took = await _delegate(bus, tmp_path, None)
    assert topic == FAILED
    assert terminal["failure_reason"] == "own-machine-timeout"
    assert took < LIMIT_S + 5
    await _assert_asked_nobody_else(bus)


async def test_own_machine_answer_ends_workflow_machine_error_is_named(
    tmp_path: Path,
) -> None:
    async def fail(bus: Bus, record: dict[str, Any]) -> None:
        await _say(
            bus, record["payload"], content="", error_message="the model is not loaded"
        )

    bus = await _bus()
    topic, terminal, _ = await _delegate(bus, tmp_path, fail)
    assert topic == FAILED
    assert terminal["failure_reason"] == "own-machine-failed"
    await _assert_asked_nobody_else(bus)


@pytest.mark.parametrize(
    "content",
    ["I cannot help with that.", "### ANSWER\nTODO"],
    ids=["refusal", "unfinished"],
)
async def test_own_machine_answer_ends_workflow_refused_by_the_gate_asks_nobody_else(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, content: str
) -> None:
    async def poor(bus: Bus, record: dict[str, Any]) -> None:
        await _say(bus, record["payload"], content=content)

    _limit(monkeypatch, LIMIT_S)
    bus = await _bus()
    topic, terminal, _ = await _delegate(bus, tmp_path, poor)
    assert topic == FAILED, terminal
    asked = [v["payload"] for v in await _values(bus, TOPIC_ID_INFERENCE_REQUEST)]
    assert {(a["route"], a["provider"]) for a in asked} == {("own-machine", MACHINE)}
    assert PROVIDER_URL not in json.dumps(asked)


@pytest.mark.parametrize(
    "foreign",
    [
        {"tenant_id": T2},
        {"provider": "edge-2"},
        {"route": "tenant-provider"},
        {"inference_attempt_id": str(uuid4())},
        {"correlation_id": str(uuid4())},
    ],
    ids=["other-tenant", "other-machine", "other-route", "other-attempt", "other-call"],
)
async def test_foreign_machine_answer_ignored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, foreign: dict[str, str]
) -> None:
    async def reply(bus: Bus, record: dict[str, Any]) -> None:
        await _say(bus, record["payload"], **foreign)

    _limit(monkeypatch, LIMIT_S)
    bus = await _bus()
    await bus.session(T1, "edge-2", served_models=("another-model",))
    await bus.session(T2, MACHINE, served_models=(OWN_MODEL,))
    topic, terminal, took = await _delegate(bus, tmp_path, reply)
    assert topic == FAILED
    assert terminal["failure_reason"] == "own-machine-timeout"
    assert took < LIMIT_S + 5
    await _assert_asked_nobody_else(bus)


async def test_own_machine_answer_ends_workflow_request_names_no_machine_or_model(
    tmp_path: Path,
) -> None:
    """OMN-28111: the caller names no machine and no model; routing picks the tenant's own.

    Another tenant's machine sorts ahead of it, and the tenant's stored provider row names a different model.
    """

    async def reply(bus: Bus, record: dict[str, Any]) -> None:
        assert (record["payload"]["provider"], record["payload"]["model"]) == (
            MACHINE,
            OWN_MODEL,
        )
        await _say(bus, record["payload"])

    bus = await _bus()
    await bus.session(T2, "edge-0", served_models=("another-tenant-model",))
    topic, terminal, _ = await _delegate(bus, tmp_path, reply)
    assert topic == COMPLETED, terminal.get("failure_reason")
    [sent] = await _values(bus, REQUEST)
    named = {"model", "runtime_id", "target_runtime_id", "provider", "backend_id"}
    assert not named & sent["payload"].keys()
    receipt = await _receipt(topic, terminal)
    assert receipt.answering_backend == "customer_local"
    assert (receipt.target_runtime_id, receipt.terminal_model_used) == (
        MACHINE,
        OWN_MODEL,
    )
    await _assert_asked_nobody_else(bus)
