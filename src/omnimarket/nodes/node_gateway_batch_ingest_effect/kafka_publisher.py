# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The door's own producer: built with the overlay's `message.max.bytes`, one delivery callback per record.

`KafkaRuntimeBusPublisher` of node_runtime_bus_forward_effect hides its producer, builds it without `message.max.bytes`
and decides every outcome through one list of failures drained by a producer-wide flush, so per-record confirmation
cannot be read from it. The door builds its producer from the same lane-binding reader that wrapper uses.
"""

from __future__ import annotations

import asyncio
import importlib
from collections.abc import Callable, Mapping
from typing import Protocol

from omnimarket.models.bus_binding.model_node_broker import ModelNodeBroker
from omnimarket.nodes.node_gateway_batch_ingest_effect.handlers.handler_lane_broker_resolve import (
    HandlerLaneBrokerResolve,
)
from omnimarket.nodes.node_gateway_batch_ingest_effect.models.model_batch_ingest import (
    ModelPublishOutcome,
    ModelWireRecord,
)
from omnimarket.nodes.node_gateway_batch_ingest_effect.models.model_lane_broker_request import (
    ModelLaneBrokerRequest,
)
from omnimarket.nodes.node_gateway_batch_ingest_effect.overlay import (
    ModelBatchIngestOverlay,
)

_LANE_BROKERS = HandlerLaneBrokerResolve()


class ProtocolProducer(Protocol):
    """The calls of a confluent-kafka producer the door makes."""

    def produce(
        self,
        topic: str,
        *,
        value: bytes,
        key: bytes | None,
        headers: list[tuple[str, bytes]],
        on_delivery: Callable[[object, object], None],
    ) -> None: ...

    def poll(self, timeout: float) -> int: ...

    def flush(self, timeout: float) -> int: ...


def broker_for_lane(
    lane: str, environ: Mapping[str, str], *, config_root: str | None = None
) -> ModelNodeBroker:
    """The broker and client transport of `lane`, as the node's lane broker handler resolves it."""
    return _LANE_BROKERS.handle(
        ModelLaneBrokerRequest(
            lane=lane, config_root=config_root, environ=dict(environ)
        )
    )


def producer_config(
    broker: ModelNodeBroker, overlay: ModelBatchIngestOverlay
) -> dict[str, str | int]:
    """The librdkafka settings: the broker's security plus the overlay's request limit and message timeout."""
    return {
        "bootstrap.servers": broker.bootstrap_servers or "",
        **broker.client_security(),
        "message.max.bytes": overlay.kafka.producer_max_request_bytes,
        "message.timeout.ms": overlay.kafka.message_timeout_ms,
    }


class KafkaConfirmingPublisher:
    """Publishes one record and decides its outcome from its own delivery callback only."""

    def __init__(
        self,
        producer: ProtocolProducer,
        *,
        message_max_bytes: int,
        confirm_timeout_s: float,
        poll_interval_s: float = 0.005,
    ) -> None:
        self._producer = producer
        self._message_max_bytes = message_max_bytes
        self._confirm_timeout_s = confirm_timeout_s
        self._poll_interval_s = poll_interval_s

    @classmethod
    def from_overlay(
        cls,
        overlay: ModelBatchIngestOverlay,
        environ: Mapping[str, str],
        *,
        broker: ModelNodeBroker | None = None,
    ) -> KafkaConfirmingPublisher:
        if broker is None:
            root = overlay.kafka.workspace_config_root
            if root is None:
                broker = broker_for_lane(overlay.kafka.lane, environ)
            else:
                broker = broker_for_lane(overlay.kafka.lane, environ, config_root=root)
        resolved = broker
        producer_cls = importlib.import_module("confluent_kafka").Producer
        return cls(
            producer_cls(producer_config(resolved, overlay)),
            message_max_bytes=overlay.kafka.producer_max_request_bytes,
            confirm_timeout_s=overlay.kafka.message_timeout_ms / 1000 + 1.0,
        )

    @property
    def message_max_bytes(self) -> int:
        return self._message_max_bytes

    async def publish(self, record: ModelWireRecord) -> ModelPublishOutcome:
        loop = asyncio.get_running_loop()
        settled: asyncio.Future[object] = loop.create_future()

        def settle(error: object) -> None:
            if not settled.done():
                settled.set_result(error)

        def on_delivery(error: object, _message: object) -> None:
            try:
                loop.call_soon_threadsafe(settle, error)
            except RuntimeError:
                return  # the loop is closed: nobody is waiting for this record any more

        try:
            self._producer.produce(
                record.topic,
                value=record.value,
                key=record.key,
                headers=list(record.headers),
                on_delivery=on_delivery,
            )
        except (BufferError, ValueError, TypeError, RuntimeError) as exc:
            return ModelPublishOutcome(
                status="publish-refused", detail=type(exc).__name__
            )
        deadline = loop.time() + self._confirm_timeout_s
        while not settled.done():
            self._producer.poll(0)
            if settled.done():
                break
            remaining = deadline - loop.time()
            if remaining <= 0:
                return ModelPublishOutcome(
                    status="delivery-unconfirmed", detail="no delivery callback"
                )
            await asyncio.wait({settled}, timeout=min(self._poll_interval_s, remaining))
        error = settled.result()
        if error is not None:
            return ModelPublishOutcome(status="publish-refused", detail=str(error))
        return ModelPublishOutcome(status="published")

    def close(self) -> None:
        self._producer.flush(5.0)


__all__ = [
    "KafkaConfirmingPublisher",
    "ProtocolProducer",
    "broker_for_lane",
    "producer_config",
]
