# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_topic_retention_apply_effect (OMN-28249): limits from the settings store, difference, apply, fit."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.handlers.node_overlay_reader import (
    NodeOverlayError,
    NodeOverlayNotFoundError,
)
from omnimarket.nodes.node_topic_retention_apply_effect.handlers.handler_topic_retention_apply import (
    HandlerTopicRetentionApply,
    answer_command,
)
from omnimarket.nodes.node_topic_retention_apply_effect.models.model_topic_retention import (
    EnumRetentionMode,
    ModelLiveTopicRetention,
    ModelTopicRetentionCommand,
    ModelVolumeReading,
)
from omnimarket.nodes.node_topic_retention_apply_effect.overlay import (
    ModelTopicRetentionOverlay,
    load_overlay,
)
from omnimarket.nodes.node_topic_retention_apply_effect.protocols import (
    TopicRetentionReadError,
    TopicRetentionWriteError,
)

pytestmark = pytest.mark.unit

CONTRACT = (
    Path(__file__).resolve().parents[4]
    / "src/omnimarket/nodes/node_topic_retention_apply_effect/contract.yaml"
)


def load_topics() -> dict[str, str]:
    """Topics by role from the node's contract."""
    return dict(yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))["topics"])


DOCUMENT: dict[str, Any] = {
    "bus_lane": "example",
    "volume_metrics_url": "http://broker.invalid:9644/public_metrics",
    "request_timeout_seconds": 5,
    "topics": [
        {"topic": "example.first.v1", "retention_bytes": 4000, "retention_ms": 700},
        {"topic": "example.second.v1", "retention_bytes": 2000, "retention_ms": 700},
    ],
}


def _live(
    retention_bytes: int = 1000,
    retention_ms: int = 100,
    partitions: int = 1,
    replicas: int = 1,
) -> ModelLiveTopicRetention:
    return ModelLiveTopicRetention(
        retention_bytes=retention_bytes,
        retention_ms=retention_ms,
        partitions=partitions,
        replicas=replicas,
    )


class FakeBroker:
    def __init__(
        self,
        live: dict[str, ModelLiveTopicRetention] | None = None,
        *,
        read_error: str | None = None,
        fail_topic: str | None = None,
        ignore_writes: bool = False,
    ) -> None:
        self.live = live or {"example.first.v1": _live(), "example.second.v1": _live()}
        self.writes: list[tuple[str, dict[str, int]]] = []
        self.read_error = read_error
        self.fail_topic = fail_topic
        self.ignore_writes = ignore_writes

    def read(self, topics: Sequence[str]) -> Mapping[str, ModelLiveTopicRetention]:
        if self.read_error is not None:
            raise TopicRetentionReadError(self.read_error)
        return {name: self.live[name] for name in topics if name in self.live}

    def alter(self, topic: str, settings: Mapping[str, int]) -> None:
        if topic == self.fail_topic:
            raise TopicRetentionWriteError("not-authorized")
        self.writes.append((topic, dict(settings)))
        if self.ignore_writes:
            return
        fields = {name.replace(".", "_"): value for name, value in settings.items()}
        self.live[topic] = self.live[topic].model_copy(update=fields)


class FakeVolume:
    def __init__(self, free_bytes: int = 1_000_000, error: str | None = None) -> None:
        self.free_bytes = free_bytes
        self.error = error

    def read(self) -> ModelVolumeReading:
        if self.error is not None:
            raise TopicRetentionReadError(self.error)
        return ModelVolumeReading(
            total_bytes=2_000_000,
            free_bytes=self.free_bytes,
            read_at="2030-01-01T00:00:00Z",
        )


def _handler(
    broker: FakeBroker, volume: FakeVolume | None = None
) -> HandlerTopicRetentionApply:
    return HandlerTopicRetentionApply(
        overlay=ModelTopicRetentionOverlay.model_validate(DOCUMENT),
        broker=broker,
        volume=volume or FakeVolume(),
    )


def _run(handler: HandlerTopicRetentionApply, mode: EnumRetentionMode | None = None):  # type: ignore[no-untyped-def]
    extra = {} if mode is None else {"mode": mode}
    return handler.handle(ModelTopicRetentionCommand(correlation_id="c-1", **extra))


def test_default_run_reports_the_difference_and_changes_nothing() -> None:
    broker = FakeBroker()
    result = _run(_handler(broker))
    assert result.status == "planned"
    assert [(d.topic, d.setting, d.live, d.wanted) for d in result.differences] == [
        ("example.first.v1", "retention.bytes", 1000, 4000),
        ("example.first.v1", "retention.ms", 100, 700),
        ("example.second.v1", "retention.bytes", 1000, 2000),
        ("example.second.v1", "retention.ms", 100, 700),
    ]
    assert result.wanted_total_bytes == 6000
    assert broker.writes == []
    assert result.changed_topics == ()


def test_apply_changes_only_the_settings_that_differ() -> None:
    broker = FakeBroker(
        {
            "example.first.v1": _live(4000, 700),
            "example.second.v1": _live(1000, 700),
        }
    )
    result = _run(_handler(broker), EnumRetentionMode.APPLY)
    assert result.status == "applied"
    assert broker.writes == [("example.second.v1", {"retention.bytes": 2000})]
    assert result.changed_topics == ("example.second.v1",)


def test_a_matching_broker_has_no_difference_and_apply_writes_nothing() -> None:
    broker = FakeBroker(
        {
            "example.first.v1": _live(4000, 700),
            "example.second.v1": _live(2000, 700),
        }
    )
    result = _run(_handler(broker), EnumRetentionMode.APPLY)
    assert (result.status, result.differences, broker.writes) == ("applied", (), [])


@pytest.mark.parametrize("mode", list(EnumRetentionMode))
def test_refuses_when_the_sum_of_the_caps_does_not_fit(mode: EnumRetentionMode) -> None:
    broker = FakeBroker()
    result = _run(_handler(broker, FakeVolume(free_bytes=5999)), mode)
    assert result.status == "refused"
    assert result.refusal_reasons == ("caps_exceed_free_space:6000>5999",)
    assert len(result.differences) == 4
    assert broker.writes == []


def test_a_sum_equal_to_the_free_space_fits() -> None:
    result = _run(_handler(FakeBroker(), FakeVolume(free_bytes=6000)))
    assert result.status == "planned"


def test_the_sum_counts_every_partition_and_replica() -> None:
    broker = FakeBroker(
        {
            "example.first.v1": _live(partitions=3),
            "example.second.v1": _live(replicas=2),
        }
    )
    result = _run(_handler(broker))
    assert result.wanted_total_bytes == 4000 * 3 + 2000 * 2


@pytest.mark.parametrize(
    ("broker", "volume", "reason"),
    [
        (FakeBroker(read_error="denied"), FakeVolume(), "topics_unreadable:denied"),
        (FakeBroker(), FakeVolume(error="down"), "volume_unreadable:down"),
        (
            FakeBroker({"example.first.v1": _live()}),
            FakeVolume(),
            "topic_missing:example.second.v1",
        ),
    ],
)
def test_an_unreadable_fact_refuses_an_apply_without_a_write(
    broker: FakeBroker, volume: FakeVolume, reason: str
) -> None:
    result = _run(_handler(broker, volume), EnumRetentionMode.APPLY)
    assert (result.status, result.refusal_reasons) == ("refused", (reason,))
    assert broker.writes == []


def test_a_failed_change_is_refused_and_names_what_was_already_changed() -> None:
    broker = FakeBroker(fail_topic="example.second.v1")
    result = _run(_handler(broker), EnumRetentionMode.APPLY)
    assert result.status == "refused"
    assert result.refusal_reasons == ("change_failed:example.second.v1:not-authorized",)
    assert result.changed_topics == ("example.first.v1",)


def test_a_change_the_broker_does_not_hold_afterwards_is_not_reported_applied() -> None:
    broker = FakeBroker(ignore_writes=True)
    result = _run(_handler(broker), EnumRetentionMode.APPLY)
    assert result.status == "refused"
    assert result.refusal_reasons == ("not_held_after_change",)


class _Store:
    def __init__(self, document: dict[str, Any] | None) -> None:
        self.document = document

    async def read_current(self, overlay_id: str) -> Mapping[str, object] | None:
        assert overlay_id == "node_topic_retention_apply_effect"
        return None if self.document is None else {"document": self.document}


def test_the_limits_are_the_settings_store_record() -> None:
    overlay = load_overlay({}, store=_Store(DOCUMENT))  # type: ignore[arg-type]
    assert [s.retention_bytes for s in overlay.topics] == [4000, 2000]


def test_a_store_without_the_record_refuses() -> None:
    with pytest.raises(NodeOverlayNotFoundError):
        load_overlay({}, store=_Store(None))  # type: ignore[arg-type]


@pytest.mark.parametrize("value", [0, -1])
def test_an_unlimited_or_empty_cap_is_not_a_setting(value: int) -> None:
    topics = [{"topic": "a", "retention_bytes": value, "retention_ms": 1}]
    with pytest.raises(NodeOverlayError):
        load_overlay({}, store=_Store({**DOCUMENT, "topics": topics}))  # type: ignore[arg-type]


def test_a_command_message_is_answered_with_the_difference_and_completion() -> None:
    topics = load_topics()
    events = answer_command(
        json.dumps({"correlation_id": "c-9"}).encode(), _handler(FakeBroker()), topics
    )
    assert [topic for topic, _ in events] == [
        topics["topic_retention_planned"],
        topics["topic_retention_run_completed"],
    ]
    body = json.loads(events[0][1])
    assert (body["correlation_id"], body["mode"]) == ("c-9", "plan")
    assert len(body["differences"]) == 4


def test_a_refused_run_is_answered_on_the_refused_topic() -> None:
    topics = load_topics()
    events = answer_command(
        json.dumps({"correlation_id": "c-9"}).encode(),
        _handler(FakeBroker(), FakeVolume(free_bytes=1)),
        topics,
    )
    assert events[0][0] == topics["topic_retention_refused"]
    assert json.loads(events[1][1])["failed"] == 1


def test_a_payload_that_is_no_command_gets_a_typed_failure() -> None:
    topics = load_topics()
    broker = FakeBroker()
    events = answer_command(b'{"mode": "apply"}', _handler(broker), topics)
    assert [topic for topic, _ in events] == [topics["topic_retention_run_failed"]]
    assert broker.writes == []
