# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The broker and data volume adapters and the CLI of node_topic_retention_apply_effect (OMN-28249)."""

from __future__ import annotations

from concurrent.futures import Future
from types import SimpleNamespace
from typing import Any

import pytest

from omnimarket.nodes.node_topic_retention_apply_effect import (
    runtime_topic_retention_apply as runtime,
)
from omnimarket.nodes.node_topic_retention_apply_effect.adapters.broker_retention import (
    ConfluentTopicRetentionBroker,
)
from omnimarket.nodes.node_topic_retention_apply_effect.adapters.data_volume import (
    parse_data_volume,
)
from omnimarket.nodes.node_topic_retention_apply_effect.protocols import (
    TopicRetentionReadError,
    TopicRetentionWriteError,
)

pytestmark = pytest.mark.unit

METRICS = """# HELP redpanda_storage_disk_free_bytes Disk storage bytes free.
redpanda_storage_disk_free_bytes{} 500.000000
redpanda_storage_disk_total_bytes{} 900.000000
redpanda_storage_disk_free_space_alert{} 0.000000
"""


def test_the_volume_reading_is_the_brokers_disk_metrics() -> None:
    reading = parse_data_volume(METRICS, read_at="2030-01-01T00:00:00Z")
    assert (reading.total_bytes, reading.free_bytes) == (900, 500)


def test_the_smallest_broker_disk_bounds_the_reading() -> None:
    text = 'redpanda_storage_disk_free_bytes{b="1"} 500\nredpanda_storage_disk_free_bytes{b="2"} 40\n'
    reading = parse_data_volume(
        text + "redpanda_storage_disk_total_bytes{} 900\n", read_at="t"
    )
    assert reading.free_bytes == 40


def test_a_page_without_the_disk_metrics_is_unreadable() -> None:
    with pytest.raises(TopicRetentionReadError, match="no_disk_metrics"):
        parse_data_volume("other_metric{} 1\n", read_at="t")


def _done(value: Any = None, error: Exception | None = None) -> Future[Any]:
    future: Future[Any] = Future()
    if error is not None:
        future.set_exception(error)
    else:
        future.set_result(value)
    return future


class _Entry:
    def __init__(self, value: str) -> None:
        self.value = value


class _Partition:
    def __init__(self, replicas: int) -> None:
        self.replicas = list(range(replicas))


class _Topic:
    error = None

    def __init__(self, partitions: int, replicas: int) -> None:
        self.partitions = {i: _Partition(replicas) for i in range(partitions)}


class FakeAdmin:
    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.altered: list[Any] = []

    def list_topics(self, timeout: float) -> Any:
        metadata = type("M", (), {})()
        metadata.topics = {"a": _Topic(3, 2)}
        return metadata

    def describe_configs(self, resources: list[Any], **_: Any) -> dict[Any, Any]:
        config = {"retention.bytes": _Entry("100"), "retention.ms": _Entry("-1")}
        return {r: _done(config, self.error) for r in resources}

    def incremental_alter_configs(
        self, resources: list[Any], **_: Any
    ) -> dict[Any, Any]:
        self.altered.extend(resources)
        return {r: _done(None, self.error) for r in resources}


def test_read_takes_the_settings_partitions_and_replicas() -> None:
    live = ConfluentTopicRetentionBroker(FakeAdmin(), timeout_seconds=1).read(
        ["a", "gone"]
    )
    assert list(live) == ["a"]
    assert (live["a"].retention_bytes, live["a"].retention_ms) == (100, -1)
    assert (live["a"].partitions, live["a"].replicas) == (3, 2)


def test_alter_sets_only_the_named_settings_incrementally() -> None:
    from confluent_kafka.admin import AlterConfigOpType

    admin = FakeAdmin()
    ConfluentTopicRetentionBroker(admin, timeout_seconds=1).alter(
        "a", {"retention.bytes": 5}
    )
    (resource,) = admin.altered
    (entry,) = resource.incremental_configs
    assert (resource.name, entry.name, entry.value) == ("a", "retention.bytes", "5")
    assert entry.incremental_operation == AlterConfigOpType.SET


def test_a_broker_error_is_typed_on_read_and_on_alter() -> None:
    broker = ConfluentTopicRetentionBroker(
        FakeAdmin(RuntimeError("secret detail")), timeout_seconds=1
    )
    with pytest.raises(TopicRetentionReadError, match=r"^RuntimeError$"):
        broker.read(["a"])
    with pytest.raises(TopicRetentionWriteError, match=r"^RuntimeError$"):
        broker.alter("a", {"retention.ms": 1})


@pytest.mark.parametrize(
    ("argv", "mode"), [([], "plan"), (["plan"], "plan"), (["apply"], "apply")]
)
def test_the_cli_applies_only_when_asked(
    argv: list[str], mode: str, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    seen: list[str] = []

    class Handler:
        def handle(self, command: Any) -> Any:
            seen.append(command.mode.value)
            return runtime.ModelTopicRetentionResult(
                correlation_id=command.correlation_id,
                mode=command.mode,
                status="planned",
            )

    overlay = SimpleNamespace(
        bus_lane="x", volume_metrics_url="http://x", request_timeout_seconds=1
    )
    monkeypatch.setattr(runtime, "load_overlay", lambda: overlay)
    monkeypatch.setattr(
        runtime.ConfluentTopicRetentionBroker, "connect", lambda *_a, **_k: None
    )
    monkeypatch.setattr(runtime, "HandlerTopicRetentionApply", lambda **_k: Handler())
    assert runtime.main(argv) == 0
    assert seen == [mode]
    assert "SUMMARY" in capsys.readouterr().out
