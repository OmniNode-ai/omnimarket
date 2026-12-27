# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One completed delegation reaches the acceptance judge over a bus (OMN-20572).

Both nodes are loaded from their contract files and wired by the runtime's own
``wire_from_manifest``, so the subscriptions, the model decode and the publication
of each handler's returned model are the runtime's, not the test's. The judge's
result is a set of rendered judge prompts. It holds no verdict.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope
from omnibase_infra.event_bus.event_bus_inmemory import EventBusInmemory
from omnibase_infra.runtime.auto_wiring.discovery import discover_contracts_from_paths
from omnibase_infra.runtime.auto_wiring.handler_wiring import wire_from_manifest
from omnibase_infra.runtime.message_dispatch_engine import MessageDispatchEngine

from omnimarket.models.delegation.wire.model_delegate_skill_terminal_projection import (
    ModelDelegateSkillTerminalProjection,
)

pytestmark = pytest.mark.unit

NODES = Path(__file__).resolve().parents[3] / "src" / "omnimarket" / "nodes"
REQUEST_NODE = "node_delegation_acceptance_judge_request_compute"
JUDGE_NODE = "node_delegation_acceptance_judge_compute"
COMPLETED = "onex.evt.omnimarket.delegate-skill-completed.v1"
JUDGE_COMMAND = "onex.cmd.omnimarket.delegation-acceptance-judge-requested.v1"
JUDGE_RESULT = "onex.evt.omnimarket.delegation-acceptance-judge-completed.v1"


async def test_completed_delegation_reaches_the_judge_over_the_bus(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("ONEX_ACTIVE_RUNTIME_PACKAGES", raising=False)
    manifest = discover_contracts_from_paths(
        [NODES / name / "contract.yaml" for name in (REQUEST_NODE, JUDGE_NODE)]
    )
    assert not manifest.errors, manifest.errors

    correlation_id = uuid4()
    completed = ModelDelegateSkillTerminalProjection(
        status="completed",
        correlation_id=correlation_id,
        task_type="document",
        model_name="the-served-model",
        prompt_text="Summarise the two facts below.\nfact one\nfact two",
        response="Fact one and fact two hold.",
        quality_gate_passed=True,
        quality_score=1.0,
    )

    bus = EventBusInmemory(environment="omn20572", group="omn20572")
    await bus.start()
    engine = MessageDispatchEngine()
    seen: dict[str, list[dict[str, Any]]] = {JUDGE_COMMAND: [], JUDGE_RESULT: []}
    judged = asyncio.Event()

    def _collect(topic: str) -> Any:
        async def _on_message(message: Any) -> None:
            seen[topic].append(json.loads(message.value))
            if topic == JUDGE_RESULT:
                judged.set()

        return _on_message

    try:
        for topic in seen:
            await bus.subscribe(
                topic, on_message=_collect(topic), group_id=f"probe.{topic}"
            )
        report = await wire_from_manifest(
            manifest,
            engine,
            event_bus=bus,
            environment="local",
        )
        assert report.total_failed == 0
        engine.freeze()

        envelope: ModelEventEnvelope[object] = ModelEventEnvelope(
            payload=completed.model_dump(mode="json"),
            correlation_id=correlation_id,
            event_type="omnimarket.delegate-skill-completed",
        )
        await bus.publish_envelope(envelope, COMPLETED)
        await asyncio.wait_for(judged.wait(), timeout=10)
    finally:
        await bus.close()

    (request,) = seen[JUDGE_COMMAND]
    (result,) = seen[JUDGE_RESULT]
    assert UUID(request["correlation_id"]) == correlation_id
    assert UUID(result["correlation_id"]) == correlation_id
    assert request["payload"]["items"][0]["item_id"] == str(correlation_id)
    assert result["payload"]["operation"] == "render"
    (batch,) = (b for b in result["payload"]["batches"] if b["role"] == "primary")
    assert batch["item_ids"] == [str(correlation_id)]
