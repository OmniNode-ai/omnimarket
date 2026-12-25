# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The flush reaches the broker through the platform bus, never a raw Kafka client.

The imperative contract guard refused this node once the build trigger made its overlay reachable from a handler:
``overlay.py`` built an ``AIOKafkaProducer`` ("raw Kafka client bypasses injected event bus", live).
"""

from __future__ import annotations

import ast
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from omnimarket.nodes.node_tenant_outbox_flush_effect.handlers import (
    tenant_event_bus_producer as producer_module,
)
from omnimarket.nodes.node_tenant_outbox_flush_effect.handlers.tenant_event_bus_producer import (
    EventBusProducer,
)

pytestmark = pytest.mark.unit

NODE_DIR = (
    Path(__file__).resolve().parents[3]
    / "src"
    / "omnimarket"
    / "nodes"
    / "node_tenant_outbox_flush_effect"
)


def test_no_module_of_the_node_names_a_raw_kafka_client() -> None:
    offenders = [
        path.name
        for path in sorted(NODE_DIR.rglob("*.py"))
        if any(
            isinstance(node, ast.Name | ast.Attribute)
            and getattr(node, "id", getattr(node, "attr", "")) == "AIOKafkaProducer"
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        )
        or "aiokafka" in path.read_text(encoding="utf-8")
    ]
    assert offenders == []


class _Bus:
    def __init__(self, fail: bool) -> None:
        self.fail = fail
        self.sent: list[tuple[str, bytes | None, bytes]] = []
        self.closed = False

    async def publish(self, topic: str, key: bytes | None, value: bytes) -> None:
        if self.fail:
            raise OSError("broker refused")
        self.sent.append((topic, key, value))


def _opens(bus: _Bus, seen: dict[str, Any]) -> Any:
    @asynccontextmanager
    async def open_bus(**kwargs: Any) -> Any:
        seen.update(kwargs)
        try:
            yield bus
        finally:
            bus.closed = True

    return open_bus


def _broker() -> SimpleNamespace:
    return SimpleNamespace(
        lane="dev",
        bootstrap_servers="broker.example:9092",
        security_protocol="PLAINTEXT",
        sasl_mechanism=None,
        sasl_username=None,
        sasl_password=None,
        overlay_path=Path("/etc/example/overlay.yaml"),
    )


@pytest.mark.asyncio
async def test_a_good_send_publishes_through_the_opened_bus_and_closes_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bus, seen = _Bus(fail=False), {}
    monkeypatch.setattr(producer_module, "open_kafka_bus", _opens(bus, seen))
    producer = EventBusProducer(_broker())
    await producer.start()
    assert not bus.sent, "start must connect to nothing"
    await producer.send_and_wait("onex.tenant.events", value=b"{}", key=b"t1")
    await producer.stop()
    assert bus.sent == [("onex.tenant.events", b"t1", b"{}")]
    assert bus.closed
    assert seen["bootstrap"] == "broker.example:9092"
    assert seen["transport"].lane == "dev"


@pytest.mark.asyncio
async def test_a_refused_publish_raises_so_the_row_stays_unpublished(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bus = _Bus(fail=True)
    monkeypatch.setattr(producer_module, "open_kafka_bus", _opens(bus, {}))
    producer = EventBusProducer(_broker())
    with pytest.raises(OSError, match="broker refused"):
        await producer.send_and_wait("onex.tenant.events", value=b"{}", key=b"t1")
    assert bus.closed
