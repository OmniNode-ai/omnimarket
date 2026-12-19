# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Every port-path gate decision is recorded and published as a gate record.

The in-process port decides in process. Its attempt record names the checks the
gate evaluated, skipped and failed and the rule that decided, keyed by
correlation id and attempt index, and the same record goes to the topic the
node's contract declares when the run has a bus.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Mapping
from decimal import Decimal
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError

from omnimarket.events.emit_effect_topic_publisher import EmitEffectTopicPublisher
from omnimarket.handlers.routing.delegation_backend_resolution import (
    ModelResolvedDelegationBackend,
)
from omnimarket.models.delegation.wire import model_delegate_skill_response
from omnimarket.models.delegation.wire.model_delegate_skill_response import (
    ModelDelegateSkillAttemptRecord,
)
from omnimarket.models.delegation.wire.model_quality_gate_record import (
    ModelQualityGateRecord,
    quality_gate_record_key,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.handlers.handler_delegate_skill import (
    _attempt_records,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports import (
    port_local_delegation_dispatch as port_mod,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_local_delegation_dispatch import (
    LocalDelegationDispatchPort,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.quality_gate_event_id import (
    quality_gate_event_id,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.quality_gate_record_recorder import (
    publish_quality_gate_record,
    quality_gate_result_topic,
)
from omnimarket.nodes.node_event_emit_effect.models.model_emit_request import (
    ModelEmitRequest,
)
from omnimarket.nodes.node_llm_delegation_call_effect import (
    ModelLlmDelegationCallRequest,
    ModelLlmDelegationCallResult,
)
from tests.bus_lane_guard import resolve_test_bus_broker

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("stub_provider_quota_reader")]

TOPIC = "onex.evt.omnibase-infra.quality-gate-result.v1"
ANSWER = "### ANSWER\n```python\ndef add(a, b):\n    return a + b\n```"
_BACKEND = ModelResolvedDelegationBackend(
    backend_id="local-coder",
    model_id="Qwen3.6-35B-A3B",
    endpoint_ref="https://local.example/v1/chat/completions",
    tier="local",
    max_tokens=4096,
    timeout_ms=30000,
)


class _Published(EmitEffectTopicPublisher):
    def __init__(self) -> None:
        self.events: list[dict[str, object]] = []

    def publish(
        self,
        *,
        topic: str,
        event_type: str,
        payload: Mapping[str, object],
        event_id: str,
        correlation_id: str | None = None,
        partition_key: str | None = None,
    ) -> bool:
        self.events.append(
            {
                "topic": topic,
                "event_type": event_type,
                "payload": dict(payload),
                "event_id": event_id,
                "correlation_id": correlation_id,
            }
        )
        return True

    def gate_events(self) -> list[dict[str, object]]:
        return [e for e in self.events if e["topic"] == TOPIC]


class _NoBus(EmitEffectTopicPublisher):
    """The emit effect with no broker: delivery is refused, never raised."""

    def publish(self, **_kwargs: object) -> bool:
        return False


class _BrokenBus(EmitEffectTopicPublisher):
    """A publisher that raises; the recorder must not let it reach the run."""

    def publish(self, **_kwargs: object) -> bool:
        raise ConnectionError("no broker")


def _port(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    publisher: EmitEffectTopicPublisher,
) -> LocalDelegationDispatchPort:
    monkeypatch.setattr(
        port_mod, "resolve_delegation_backend", lambda *_a, **_k: _BACKEND
    )
    monkeypatch.setattr(port_mod, "next_eligible_tier", lambda *_a, **_k: None)
    monkeypatch.setattr(port_mod, "tier_for_backend", lambda _backend_id: "local")
    monkeypatch.setattr(
        port_mod, "resolve_task_class_max_escalations", lambda _task_type: 0
    )

    def _effect(
        request: ModelLlmDelegationCallRequest,
    ) -> ModelLlmDelegationCallResult:
        return ModelLlmDelegationCallResult(
            request_id=request.request_id,
            success=True,
            content=ANSWER,
            tokens_in=10,
            tokens_out=20,
            latency_ms=5,
            actual_cost_usd=Decimal("0"),
            savings_usd=Decimal("0"),
        )

    return LocalDelegationDispatchPort(
        effect_handler=_effect,
        evidence_db_path=tmp_path / "d.sqlite",
        effect_process_boundary=False,
        terminal_publisher=publisher,
    )


def _dispatch(
    port: LocalDelegationDispatchPort, correlation_id: UUID
) -> dict[str, object]:
    return asyncio.run(
        port.dispatch(
            prompt="add two ints",
            task_type="code_generation",
            correlation_id=correlation_id,
            max_tokens=256,
            source_file_path=None,
            source_session_id=None,
            wait=True,
            execution_timeout_seconds=240,
            terminal_delivery_margin_seconds=60,
            quality_contract_mode="extend_task_class",
            acceptance_criteria=(),
            tenant_id=None,
            named_tests=None,
        )
    )


def _attempt_gate_records(result: dict[str, object]) -> list[ModelQualityGateRecord]:
    """The gate records the port wrote onto its attempt records, in ladder order."""
    attempts = result["attempts"]
    assert isinstance(attempts, list)
    return [
        ModelQualityGateRecord.model_validate(attempt["gate_record"])
        for attempt in attempts
        if isinstance(attempt, dict) and attempt.get("gate_record") is not None
    ]


def test_port_gate_decision_recorded(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A code attempt whose tests were not named records the check it skipped."""
    correlation_id = uuid4()
    result = _dispatch(_port(monkeypatch, tmp_path, _Published()), correlation_id)

    (record,) = _attempt_gate_records(result)
    assert record.correlation_id == correlation_id
    assert record.task_type == "code_generation"
    assert "passes_existing_tests" in record.checks_skipped
    assert record.checks_evaluated
    assert record.checks_failed == tuple(
        e.rule for e in record.checks_evaluated if not e.passed
    )
    assert record.deciding_rule


def test_port_gate_record_keyed_by_attempt(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The key is correlation id plus attempt index; a rerun repeats it."""
    correlation_id = uuid4()
    first = _attempt_gate_records(
        _dispatch(_port(monkeypatch, tmp_path, _Published()), correlation_id)
    )
    rerun = _attempt_gate_records(
        _dispatch(_port(monkeypatch, tmp_path, _Published()), correlation_id)
    )

    assert [r.record_key for r in first] == [f"{correlation_id}:0"]
    assert [r.record_key for r in rerun] == [r.record_key for r in first]
    receipt_keys = {r.record_key: r for r in (*first, *rerun)}
    assert len(receipt_keys) == 1


def test_port_gate_record_published(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The published record is the attempt's record, on the declared topic."""
    published = _Published()
    correlation_id = uuid4()
    result = _dispatch(_port(monkeypatch, tmp_path, published), correlation_id)

    assert quality_gate_result_topic() == TOPIC
    (event,) = published.gate_events()
    assert event["event_type"] == "omnibase-infra.quality-gate-result"
    assert event["correlation_id"] == str(correlation_id)
    (record,) = _attempt_gate_records(result)
    assert ModelQualityGateRecord.model_validate(event["payload"]) == record
    assert event["event_id"] == quality_gate_event_id(record.record_key)
    assert ModelEmitRequest(event_type="x", event_id=str(event["event_id"]))


def test_port_gate_record_published_inmemory_bus_carries_same_record(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The in-memory emit path delivers the JSON the attempt record holds."""
    sent: list[tuple[str, bytes]] = []

    class _InMemoryPublisher(EmitEffectTopicPublisher):
        """What the emit effect does on the in-memory bus: the payload as JSON."""

        def publish(self, **kwargs: object) -> bool:
            sent.append((str(kwargs["topic"]), json.dumps(kwargs["payload"]).encode()))
            return True

    result = _dispatch(_port(monkeypatch, tmp_path, _InMemoryPublisher()), uuid4())
    ((topic, value),) = [(t, v) for t, v in sent if t == TOPIC]
    (record,) = _attempt_gate_records(result)
    assert topic == TOPIC
    assert ModelQualityGateRecord.model_validate(json.loads(value)) == record


@pytest.mark.kafka
def test_redpanda_overlay_returns_the_same_gate_record(
    tmp_path: Path,
) -> None:
    """Redpanda gives back the record that was published (lab, -m kafka)."""
    from confluent_kafka import Consumer, Producer

    bootstrap = resolve_test_bus_broker()
    record = ModelQualityGateRecord(
        record_key=f"{uuid4()}:0",
        correlation_id=uuid4(),
        attempt_index=0,
        task_type="code_generation",
        passed=True,
        fail_category="pass",
        quality_score=1.0,
        checks_skipped=("passes_existing_tests",),
        deciding_rule="accepted",
    )
    producer = Producer({"bootstrap.servers": bootstrap})
    sent: list[object] = []
    producer.produce(
        TOPIC,
        key=str(record.correlation_id).encode(),
        value=json.dumps(record.model_dump(mode="json")).encode(),
        on_delivery=lambda err, _msg: sent.append(err),
    )
    producer.flush(10)
    assert sent == [None]
    consumer = Consumer(
        {
            "bootstrap.servers": bootstrap,
            "group.id": f"gate-record-{uuid4()}",
            "auto.offset.reset": "earliest",
        }
    )
    consumer.subscribe([TOPIC])
    try:
        found = None
        for _ in range(60):
            message = consumer.poll(1.0)
            if message is None or message.error():
                continue
            if message.key() == str(record.correlation_id).encode():
                found = ModelQualityGateRecord.model_validate_json(
                    message.value() or b""
                )
                break
    finally:
        consumer.close()
    assert found == record


def test_port_gate_record_without_bus(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """No bus: the run completes and the record rides the attempt record only."""
    result = _dispatch(_port(monkeypatch, tmp_path, _NoBus()), uuid4())

    assert result["status"] == "completed"
    assert len(_attempt_gate_records(result)) == 1
    record = _attempt_gate_records(result)[0]
    assert publish_quality_gate_record(None, record) is False
    assert publish_quality_gate_record(_NoBus(), record) is False
    assert publish_quality_gate_record(_BrokenBus(), record) is False


_OLD_ATTEMPT = {
    "tier": "local",
    "backend_id": "local-coder",
    "model_id": "m",
    "quality_gate_passed": True,
}


def test_attempt_record_without_gate_record_still_parses() -> None:
    """An older recording carries no gate_record; it parses and re-dumps without one."""
    record = ModelDelegateSkillAttemptRecord.model_validate(_OLD_ATTEMPT)
    assert "gate_record" not in record.model_dump(mode="json")


def test_attempt_record_carrying_gate_record_still_parses() -> None:
    """Consumer first: an attempt that carries a gate record decodes (OMN-18868)."""
    gate_record = ModelQualityGateRecord(
        record_key=f"{uuid4()}:0",
        correlation_id=uuid4(),
        attempt_index=0,
        task_type="code_generation",
        passed=True,
        fail_category="pass",
        quality_score=1.0,
        checks_skipped=("passes_existing_tests",),
        deciding_rule="accepted",
    )
    record = ModelDelegateSkillAttemptRecord.model_validate(
        _OLD_ATTEMPT | {"gate_record": gate_record.model_dump(mode="json")}
    )
    assert record.quality_gate_passed is True
    assert "gate_record" not in model_delegate_skill_response._FORTHCOMING_ATTEMPT_KEYS
    assert "gate_record" in ModelDelegateSkillAttemptRecord.model_fields
    assert record.gate_record == gate_record
    assert record.model_dump(mode="json")["gate_record"] == gate_record.model_dump(
        mode="json"
    )


def test_attempt_record_with_another_unknown_key_is_still_refused() -> None:
    """Only the named forthcoming key is accepted; any other is still refused."""
    with pytest.raises(ValidationError, match=r"extra_forbidden|Extra inputs"):
        ModelDelegateSkillAttemptRecord.model_validate(_OLD_ATTEMPT | {"surprise": 1})


def test_port_gate_record_rides_a_decodable_attempt_ladder(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The handler decodes the port's attempts while they carry the gate record."""
    result = _dispatch(_port(monkeypatch, tmp_path, _NoBus()), uuid4())

    assert len(_attempt_gate_records(result)) == 1
    assert len(_attempt_records(result)) == 1


def test_port_gate_record_survives_the_attempt_record_decode(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The receipt is written from the decoded attempt: the record must survive it."""
    result = _dispatch(_port(monkeypatch, tmp_path, _NoBus()), uuid4())

    (wire_record,) = _attempt_gate_records(result)
    (attempt,) = _attempt_records(result)
    assert attempt.gate_record == wire_record


def _gate_record(correlation_id: UUID, attempt_index: int) -> ModelQualityGateRecord:
    return ModelQualityGateRecord(
        record_key=quality_gate_record_key(correlation_id, attempt_index),
        correlation_id=correlation_id,
        attempt_index=attempt_index,
        task_type="code_generation",
        passed=True,
        fail_category="pass",
        quality_score=1.0,
        checks_skipped=("passes_existing_tests",),
        deciding_rule="accepted",
    )


class _EmitBoundary(EmitEffectTopicPublisher):
    """Builds the real emit request from what the producer passes, then records it."""

    def __init__(self) -> None:
        self.requests: list[ModelEmitRequest] = []

    def publish(
        self,
        *,
        topic: str,
        event_type: str,
        payload: Mapping[str, object],
        event_id: str,
        correlation_id: str | None = None,
        partition_key: str | None = None,
    ) -> bool:
        self.requests.append(
            ModelEmitRequest(
                event_type=event_type,
                payload=dict(payload),
                correlation_id=correlation_id,
                topic=topic,
                partition_key=partition_key,
                event_id=event_id,
            )
        )
        return True


@pytest.mark.parametrize("attempt_index", [0, 1, 7])
def test_gate_record_event_id_accepted_by_emit_request(attempt_index: int) -> None:
    """The real emit request takes the identifier; key and partition are kept."""
    boundary = _EmitBoundary()
    record = _gate_record(uuid4(), attempt_index)

    assert publish_quality_gate_record(boundary, record) is True

    (request,) = boundary.requests
    assert request.payload["record_key"] == record.record_key  # type: ignore[index]
    assert ":" in record.record_key
    assert request.partition_key == str(record.correlation_id)
    assert request.correlation_id == str(record.correlation_id)


def test_gate_record_event_identity_stable_on_replay() -> None:
    """Replaying one attempt repeats its identifier."""
    correlation_id = uuid4()
    first, replay = _EmitBoundary(), _EmitBoundary()
    publish_quality_gate_record(first, _gate_record(correlation_id, 2))
    publish_quality_gate_record(replay, _gate_record(correlation_id, 2))
    assert first.requests[0].event_id == replay.requests[0].event_id


def test_gate_record_event_identity_distinct_per_attempt_and_correlation() -> None:
    """Distinct attempts and distinct correlations never share an identifier."""
    a, b = uuid4(), uuid4()
    boundary = _EmitBoundary()
    for correlation_id in (a, b):
        for attempt_index in (0, 1, 2):
            publish_quality_gate_record(
                boundary, _gate_record(correlation_id, attempt_index)
            )
    ids = [r.event_id for r in boundary.requests]
    assert len(ids) == len(set(ids)) == 6


def test_gate_record_event_identity_encoding_is_injective() -> None:
    """Keys that differ only in an escaped character stay distinct."""
    keys = ["a:0", "a_3a0", "a-0", "a.0", "a__0", "a_0"]
    ids = [quality_gate_event_id(k) for k in keys]
    assert len(set(ids)) == len(keys)
    for event_id in ids:
        assert ModelEmitRequest(event_type="x", event_id=event_id)
