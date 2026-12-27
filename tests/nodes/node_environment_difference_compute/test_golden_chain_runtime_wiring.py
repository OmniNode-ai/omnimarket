# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A command on the node's declared topic reaches it through the runtime's own auto-wiring; only the bus is in memory."""

from __future__ import annotations

import asyncio
import contextlib
from pathlib import Path
from uuid import uuid4

import pytest
from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope
from omnibase_infra.event_bus.event_bus_inmemory import EventBusInmemory
from omnibase_infra.runtime.auto_wiring.discovery import discover_contracts_from_paths
from omnibase_infra.runtime.auto_wiring.handler_wiring import wire_from_manifest
from omnibase_infra.runtime.auto_wiring.models import ModelAutoWiringManifest
from omnibase_infra.runtime.message_dispatch_engine import MessageDispatchEngine

pytestmark = pytest.mark.unit

_CONTRACT = (
    Path(__file__).parents[3]
    / "src"
    / "omnimarket"
    / "nodes"
    / "node_environment_difference_compute"
    / "contract.yaml"
)
_FIXTURES = Path(__file__).parent / "fixtures"
_COMMAND_TOPIC = "onex.cmd.omnimarket.environment-difference-compute-start.v1"
_TERMINAL_TOPIC = "onex.evt.omnimarket.environment-difference-compute-completed.v1"


async def test_command_on_the_declared_topic_is_answered_without_values() -> None:
    manifest = discover_contracts_from_paths([_CONTRACT])
    assert not manifest.errors, manifest.errors
    bus = EventBusInmemory(environment="env-difference", group="env-difference")
    await bus.start()
    answers: list[bytes] = []
    answered = asyncio.Event()

    async def _collect(message: object) -> None:
        answers.append(bytes(getattr(message, "value", b"")))
        answered.set()

    await bus.subscribe(_TERMINAL_TOPIC, on_message=_collect, group_id="probe")
    engine = MessageDispatchEngine()
    report = await wire_from_manifest(
        ModelAutoWiringManifest(contracts=tuple(manifest.contracts)),
        engine,
        event_bus=bus,
        environment="local",
    )
    assert report.total_failed == 0
    assert report.total_wired == 1
    engine.freeze()

    envelope: ModelEventEnvelope[object] = ModelEventEnvelope(
        payload={
            "manifests": {
                env: (_FIXTURES / f"{env}.rendered.txt").read_text()
                for env in ("cloud_dev", "staging", "test", "production")
            },
        },
        correlation_id=uuid4(),
    )
    await bus.publish(_COMMAND_TOPIC, None, envelope.model_dump_json().encode(), None)
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(answered.wait(), timeout=20)
    await bus.close()

    assert len(answers) == 1, "the node never answered the command"
    body = answers[0].decode()
    compact = body.replace(" ", "")
    assert '"status":"compared"' in compact, body
    assert '"difference_count":9' in compact, body
    assert "VALUE-SENTINEL" not in body
