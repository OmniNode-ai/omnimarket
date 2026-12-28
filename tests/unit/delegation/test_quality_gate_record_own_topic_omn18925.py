# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The bare gate record has its own topic; neither reader takes the other shape.

The in-process port publishes ``ModelQualityGateRecord``; the bus reducer
publishes ``ModelQualityGateResult``. On one topic the result's reader refused
every record and dead-lettered it (OMN-18925).
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
import yaml
from omnibase_infra.enums import EnumDispatchStatus
from pydantic import ValidationError

import omnimarket.nodes as nodes_pkg
from omnimarket.models.delegation.wire.model_quality_gate import (
    ModelQualityGateResult,
)
from omnimarket.models.delegation.wire.model_quality_gate_record import (
    ModelQualityGateRecord,
    quality_gate_record_key,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.quality_gate_record_recorder import (
    ProtocolGateRecordPublisher,
    publish_quality_gate_record,
)
from omnimarket.nodes.node_delegation_orchestrator.dispatchers.dispatcher_quality_gate_result import (
    DispatcherQualityGateResult,
)
from omnimarket.nodes.node_projection_live_events.handlers.handler_projection_live_events import (
    _classify_topic,
)

pytestmark = pytest.mark.unit

RESULT_TOPIC = "onex.evt.omnibase-infra.quality-gate-result.v1"  # onex-topic-allow: the bus result topic under test
_NODES = Path(nodes_pkg.__file__).resolve().parent


def _contract(node: str) -> dict[str, Any]:
    raw = yaml.safe_load((_NODES / node / "contract.yaml").read_text("utf-8"))
    assert isinstance(raw, dict)
    return raw


def _record() -> ModelQualityGateRecord:
    correlation_id = uuid4()
    return ModelQualityGateRecord(
        record_key=quality_gate_record_key(correlation_id, 0),
        correlation_id=correlation_id,
        attempt_index=0,
        task_type="code_generation",
        passed=True,
        fail_category="pass",
        quality_score=1.0,
        deciding_rule="accepted",
    )


def _published_target() -> tuple[str, str]:
    """The topic and event type the in-process producer really sends."""
    publisher = MagicMock(spec=ProtocolGateRecordPublisher)
    publisher.publish.return_value = True
    assert publish_quality_gate_record(publisher, _record())
    sent: Mapping[str, str] = publisher.publish.call_args.kwargs
    return sent["topic"], sent["event_type"]


def test_record_is_published_on_its_own_declared_topic() -> None:
    topic, event_type = _published_target()
    assert topic != RESULT_TOPIC

    producer = _contract("node_delegate_skill_orchestrator")
    assert topic in producer["event_bus"]["publish_topics"]
    assert RESULT_TOPIC not in producer["event_bus"]["publish_topics"]
    assert {"event_type": event_type, "topic": topic} in [
        {"event_type": e["event_type"], "topic": e["topic"]}
        for e in producer["published_events"]
    ]
    registry = yaml.safe_load(
        (_NODES / "node_emit_daemon/registries/topics.yaml").read_text("utf-8")
    )
    fan_out = registry["events"][event_type]["fan_out"]
    assert [target["topic"] for target in fan_out] == [topic]


def test_no_result_reader_subscribes_to_the_record_topic() -> None:
    topic, _ = _published_target()
    for node in ("node_delegation_orchestrator", "node_projection_delegation"):
        assert topic not in _contract(node)["event_bus"]["subscribe_topics"]


def test_the_record_reader_moved_with_the_producer() -> None:
    topic, _ = _published_target()
    live = _contract("node_projection_live_events")
    assert topic in live["event_bus"]["subscribe_topics"]
    assert topic in [r["topic"] for r in live["handler_routing"]["handlers"]]
    assert _classify_topic(topic) == ("EVALUATION", "omnimarket")


@pytest.mark.asyncio
async def test_the_result_reader_refuses_a_record() -> None:
    handler = MagicMock()
    result = await DispatcherQualityGateResult(handler).handle(
        {"payload": _record().model_dump(mode="json")}
    )
    assert result.status == EnumDispatchStatus.INVALID_MESSAGE
    handler.handle_gate_result.assert_not_called()


def test_the_record_reader_refuses_a_result() -> None:
    result = ModelQualityGateResult(
        correlation_id=uuid4(), passed=True, quality_score=1.0
    )
    with pytest.raises(ValidationError):
        ModelQualityGateRecord.model_validate(result.model_dump(mode="json"))
