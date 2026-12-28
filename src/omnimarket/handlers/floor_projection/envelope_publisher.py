# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A producer's one publication of a floor projection on its snapshot topic."""

from __future__ import annotations

import logging
import sys
from collections.abc import Mapping
from typing import Any

from aiokafka.record.default_records import DefaultRecordBatchBuilder
from omnibase_infra.errors import EventPayloadTooLargeError, ModelInfraErrorContext
from omnibase_infra.event_bus.models.config import ModelKafkaEventBusConfig
from omnibase_infra.handlers.kafka_publish_headers import (
    headers_for_unheadered_publish,
)

from omnimarket.handlers.overlay_store.bus_opener import open_lane_bus, workspace_root
from omnimarket.models.floor_projection import (
    DEFAULT_SIZE_WARNING_SHARE,
    ModelFloorProjectionEnvelope,
    ModelFloorProjectionPublishOverlay,
    ModelFloorProjectionPublishSize,
)

logger = logging.getLogger(__name__)


def _bus_config(bus: Any) -> ModelKafkaEventBusConfig:
    """The config the bus produces with; a bus that carries none is read as the Kafka bus config resolves."""
    config = getattr(bus, "config", None)
    if isinstance(config, ModelKafkaEventBusConfig):
        return config
    return ModelKafkaEventBusConfig.default()


def _record_size(topic: str, key: bytes, value: bytes, environment: str) -> int:
    """The size the producer checks against its limit: key, value and the headers the bus adds to an unheadered publish."""
    headers = headers_for_unheadered_publish(
        topic, value, environment=environment, minted_identity_topics={topic}
    )
    wire = [
        (name, str(text).encode("utf-8"))
        for name, text in headers.model_dump(mode="json", exclude_none=True).items()
    ]
    return int(DefaultRecordBatchBuilder.estimate_size_in_bytes(key, value, wire))


def envelope_key(topic: str, envelope: ModelFloorProjectionEnvelope) -> bytes:
    """The projection id; on a snapshot topic a part adds its index and a change its number, so compaction keeps
    every part and every change since the full copy.

    On any other topic every part keeps the projection id: one partition, in order, to the one consumer that joins them.
    """
    if ".snapshot." in topic and envelope.change_seq is not None:
        return f"{envelope.projection_id}:change-{envelope.change_seq}".encode()
    if envelope.chunk_index is None or ".snapshot." not in topic:
        return envelope.projection_id.encode("utf-8")
    return f"{envelope.projection_id}:part-{envelope.chunk_index}".encode()


async def publish_envelope(
    bus: Any,
    topic: str,
    envelope: ModelFloorProjectionEnvelope,
    *,
    size_warning_share: float = DEFAULT_SIZE_WARNING_SHARE,
    record_by_keyword: bool = False,
) -> ModelFloorProjectionPublishSize:
    """Publish keyed so a compacted topic keeps the newest publication of each projection, every part of it.

    The size, the producer's limit and the share used are written to stderr before the send (no producer configures
    logging), warned above ``size_warning_share`` and named again in a size refusal (OMN-26167).

    A lane bus takes the key and value by position; ``record_by_keyword`` is for the bus the runtime hands a handler,
    which is given them by name.
    """
    key = envelope_key(topic, envelope)
    value = envelope.model_dump_json().encode("utf-8")
    config = _bus_config(bus)
    size = ModelFloorProjectionPublishSize(
        topic=topic,
        size_bytes=_record_size(topic, key, value, config.environment),
        limit_bytes=config.max_request_size,
    )
    sys.stderr.write(f"{size.statement()}\n")
    if size.share > size_warning_share:
        logger.warning("%s is above the share %s", size.statement(), size_warning_share)
    try:
        if record_by_keyword:
            await bus.publish(topic, key=key, value=value)
        else:
            await bus.publish(topic, key, value)
    except EventPayloadTooLargeError as exc:
        raise EventPayloadTooLargeError(
            f"refused {size.statement()}: {exc.message}",
            context=ModelInfraErrorContext.with_correlation(
                operation="publish", target_name=topic
            ),
            payload_size_bytes=size.size_bytes,
            max_request_size_bytes=size.limit_bytes,
            topic=topic,
        ) from exc
    return size


async def publish_with_overlay(
    overlay: ModelFloorProjectionPublishOverlay,
    env: Mapping[str, str],
    topic: str,
    envelope: ModelFloorProjectionEnvelope,
) -> bool:
    """Publish on the bus the overlay names. The in-memory bus is the default and holds the publication nowhere: False."""
    if overlay.bus == "inmemory":
        return False
    bootstrap = overlay.kafka_bootstrap
    async with open_lane_bus(
        bus="kafka",
        lane=None if bootstrap else overlay.bus_lane,
        kafka_bootstrap=bootstrap,
        root=workspace_root(env),
    ) as bus:
        await publish_envelope(
            bus, topic, envelope, size_warning_share=overlay.size_warning_share
        )
    return True
