# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Every consumer of delegate-skill-failed.v1 skips the publisher-malformed command terminal (OMN-27443).

The topic carries the runtime's typed terminal for a command it refused as
``publisher_malformed`` (``ModelMalformedCommandTerminal``: topic, correlation_id,
workflow_id, failure_class, origin_topic) beside the delegation terminals. It has no
``task_type``, so ``ModelDelegateSkillTerminalProjection`` refuses it. Each consumer that
parses the topic skips it by name; a failed terminal that names neither refusal class and
no ``task_type`` is still refused.
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock
from uuid import UUID

import pytest
import yaml
from omnibase_infra.models.dispatch.model_malformed_command_terminal import (
    ModelMalformedCommandTerminal,
)
from pydantic import ValidationError

from omnimarket.models.delegation.wire.model_delegate_skill_response import (
    ModelDelegateSkillFailed,
)
from omnimarket.models.delegation.wire.model_delegate_skill_terminal_projection import (
    ModelDelegateSkillTerminalProjection,
)
from omnimarket.nodes.node_log_persistence_effect.handlers.handler_log_persistence_effect import (
    NodeLogPersistenceEffect,
)
from omnimarket.nodes.node_projection_delegation.handlers.handler_delegation import (
    DelegationProjectionRunner,
)
from omnimarket.nodes.node_projection_delegation.handlers.handler_projection_delegation import (
    HandlerProjectionDelegation,
)
from omnimarket.nodes.node_projection_savings.handlers.handler_projection_savings import (
    HandlerProjectionSavings,
)
from omnimarket.nodes.node_projection_savings.handlers.handler_savings import (
    SavingsProjectionRunner,
)
from omnimarket.projection.envelope import is_command_refusal_terminal
from omnimarket.projection.protocol_database import InmemoryDatabaseAdapter
from omnimarket.projection.runner import MessageMeta

pytestmark = pytest.mark.unit

FAILED_TOPIC = "onex.evt.omnimarket.delegate-skill-failed.v1"
NODES = Path(__file__).resolve().parents[1] / "src" / "omnimarket" / "nodes"
T0 = datetime(2026, 12, 11, 10, 9, 30, tzinfo=UTC)

#: The payload of a recorded dev-lane event: what the runtime's dispatch engine publishes.
RECORDED_PAYLOAD: dict[str, Any] = ModelMalformedCommandTerminal(
    topic=FAILED_TOPIC,
    correlation_id=UUID("a48cb077-3402-4151-aad4-fb8922f0fe28"),
    failure_code="ONEX_CORE_345_ENVELOPE_VALIDATION_FAILED",
    failure_reason="prompt: String should have at least 1 character",
    origin_topic="onex.cmd.omnimarket.delegate-skill.v1",
).model_dump(mode="json")

# AC1: the sender of every event on the topic and the model of its payload. The runtime's
# dispatch engine is not a node of this repository, so it is named by its omnibase_infra model.
PRODUCERS: dict[str, str] = {
    "node_delegate_skill_orchestrator": "ModelDelegateSkillFailed",
    "node_typed_decision_effect": "ModelDelegateSkillFailed",
}
RUNTIME_PRODUCER_MODEL = ModelMalformedCommandTerminal


def _kernel_seam_delivery(payload: dict[str, Any]) -> dict[str, Any]:
    """What a deployed handler receives: the payload plus injected keys, no ``_envelope``."""
    return {
        **payload,
        "_event_type": "delegate-skill-failed",
        "_topic": FAILED_TOPIC,
        "_envelope_id": "864dbb42-9f91-54b7-9d4e-5e6d379dc077",
        "_envelope_timestamp": T0,
    }


def _meta() -> MessageMeta:
    return MessageMeta(
        partition=0, offset=143136, fallback_id=RECORDED_PAYLOAD["correlation_id"]
    )


async def _publish(topic: str, value: bytes) -> None:
    return


def _topic_publishers() -> set[str]:
    found: set[str] = set()
    for contract_path in sorted(NODES.glob("*/contract.yaml")):
        contract = yaml.safe_load(contract_path.read_text()) or {}
        published = (contract.get("event_bus") or {}).get("publish_topics") or []
        events = [
            e.get("topic")
            for e in contract.get("published_events") or []
            if isinstance(e, dict)
        ]
        if FAILED_TOPIC in published or FAILED_TOPIC in events:
            found.add(contract_path.parent.name)
    return found


def test_every_contract_producer_of_the_failed_topic_is_listed() -> None:
    assert _topic_publishers() == set(PRODUCERS), (
        "a node publishes delegate-skill-failed.v1 and is not listed in PRODUCERS "
        "(or a listed node stopped): name its payload model and prove each consumer skips or parses it"
    )


def test_the_runtime_producer_model_is_the_recorded_payload() -> None:
    model = RUNTIME_PRODUCER_MODEL.model_validate(RECORDED_PAYLOAD)
    assert model.failure_class == "publisher_malformed"
    assert "task_type" not in RUNTIME_PRODUCER_MODEL.model_fields


def test_the_terminal_projection_refuses_the_recorded_payload() -> None:
    with pytest.raises(ValidationError, match="task_type"):
        ModelDelegateSkillTerminalProjection.from_payload(RECORDED_PAYLOAD)


def test_the_orchestrator_failed_terminal_is_not_a_command_refusal() -> None:
    terminal = ModelDelegateSkillFailed(
        status="failed",
        correlation_id="0c2b1f64-5a1e-4e0b-8f0e-3d6f1a9a7b10",
        task_type="research",
    )
    assert not is_command_refusal_terminal(terminal.model_dump(mode="json"))


def test_the_recorded_payload_is_a_command_refusal_terminal() -> None:
    assert is_command_refusal_terminal(_kernel_seam_delivery(RECORDED_PAYLOAD))


def test_a_failed_terminal_with_no_refusal_class_is_still_malformed() -> None:
    bare = {k: v for k, v in RECORDED_PAYLOAD.items() if k != "failure_class"}
    assert not is_command_refusal_terminal(_kernel_seam_delivery(bare))
    assert not is_command_refusal_terminal(
        _kernel_seam_delivery({**RECORDED_PAYLOAD, "task_type": "research"})
    )


def test_the_delegation_projection_runner_skips_it() -> None:
    runner = DelegationProjectionRunner(publish_fn=_publish)
    dlq = AsyncMock(return_value=True)
    runner._route_malformed_to_dlq = dlq  # type: ignore[method-assign]
    ok = asyncio.run(
        runner._project_delegate_skill_terminal(
            _kernel_seam_delivery(RECORDED_PAYLOAD), _meta()
        )
    )
    assert ok is True
    assert dlq.await_count == 0


def test_the_savings_runner_skips_it() -> None:
    runner = SavingsProjectionRunner(publish_fn=_publish)
    dlq = AsyncMock(return_value=True)
    runner._route_malformed_to_dlq = dlq  # type: ignore[method-assign]
    ok = asyncio.run(
        runner._project_delegate_skill_savings(
            _kernel_seam_delivery(RECORDED_PAYLOAD), _meta(), write_tenant="t"
        )
    )
    assert ok is True
    assert dlq.await_count == 0


def test_the_savings_handler_skips_it() -> None:
    db = InmemoryDatabaseAdapter()
    out = HandlerProjectionSavings().handle(
        {**RECORDED_PAYLOAD, "_db": db, "_event_type": "delegate-skill-failed"}
    )
    assert out["rows_upserted"] == 0


def test_the_delegation_handler_skips_it() -> None:
    db = InmemoryDatabaseAdapter()
    out = HandlerProjectionDelegation().handle(
        {**RECORDED_PAYLOAD, "_db": db, "_event_type": "delegate-skill-failed"}
    )
    assert out["rows_upserted"] == 0


def test_the_log_persistence_effect_skips_it() -> None:
    db = InmemoryDatabaseAdapter()
    out = NodeLogPersistenceEffect(pg_dsn="").handle(
        {**_kernel_seam_delivery(RECORDED_PAYLOAD), "_db": db}
    )
    assert out["rows_upserted"] == 0
    assert db.query("log_entries") == []


def test_the_work_ledger_mirror_skips_it(tmp_path: Path) -> None:
    from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope
    from omnibase_infra.event_bus.event_bus_inmemory import EventBusInmemory

    from omnimarket.delegated_test_loop.lab_run_bus import event_type_for
    from tests.unit.work_ledger_bus.test_delegation_terminal import _host, _Runner

    async def scenario() -> None:
        path = tmp_path / "ledger.md"
        path.write_text("# Ledger\n")
        runner = _Runner(path)
        bus = EventBusInmemory(environment="local", group="delegation-ledger-refusal")
        await bus.start()
        host = _host(bus, runner, path)
        failures: list[bytes] = []

        async def record(message: Any) -> None:
            failures.append(message.value)

        await bus.subscribe(host.topics.failure, on_message=record, group_id="probe")
        await host.start()
        try:
            envelope = ModelEventEnvelope[dict[str, object]](
                payload=dict(RECORDED_PAYLOAD), event_type=event_type_for(FAILED_TOPIC)
            )
            await bus.publish(
                host.delegation_topics[1], None, envelope.model_dump_json().encode()
            )
            await host.drain()
            assert runner.calls == []
            assert failures == [], [json.loads(f) for f in failures]
        finally:
            await host.stop()
            await bus.close()

    asyncio.run(scenario())
