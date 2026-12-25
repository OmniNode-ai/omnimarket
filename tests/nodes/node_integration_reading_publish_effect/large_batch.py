# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A pass too large for one record, and the publisher runs the OMN-26167 tests share."""

from __future__ import annotations

import asyncio
from datetime import datetime

from omnimarket.handlers.emission_sink import InMemoryEmissionSink
from omnimarket.models.floor_projection import (
    ModelFloorProjectionEnvelope,
    ModelFloorProjectionPublishOverlay,
)
from omnimarket.models.integration_reading import ModelIntegrationReadingBatch
from omnimarket.nodes.node_floor_owner_map_publish_effect.handlers import (
    InMemoryEnvelopePublisher,
)
from omnimarket.nodes.node_integration_reading_publish_effect import (
    runtime_integration_reading_publish as runtime,
)

LARGE_COUNT = 1581
TOPIC = "integration-snapshot-under-test"
AS_OF = "2026-11-20T11:47:56Z"
OVERLAY = ModelFloorProjectionPublishOverlay(
    bus="inmemory", projection_id="integration"
)


def batch(count: int, *, as_of: str = AS_OF) -> ModelIntegrationReadingBatch:
    readings = [
        {
            "repository": "omnimarket",
            "number": number,
            "title": f"change {number} " + "t" * 60,
            "merged_at": "2026-11-11T22:44:00Z",
            "target": "a schedule the node installs",
            "state": "not_running",
            "gap_class": "needs_unit",
            "gap": "g" * 260,
            "step": "install the unit and read one clean run",
            "owner": "none",
            "read_at": as_of,
            "origin": "integration-pass:test",
        }
        for number in range(1, count + 1)
    ]
    return ModelIntegrationReadingBatch.model_validate(
        {"as_of": as_of, "origin": "integration-pass:test", "readings": readings}
    )


def publish(
    reading_batch: ModelIntegrationReadingBatch,
) -> list[ModelFloorProjectionEnvelope]:
    """Every record the publish node's runtime hands the publisher for one pass."""
    publisher = InMemoryEnvelopePublisher()
    asyncio.run(
        runtime.run(
            reading_batch,
            OVERLAY,
            publisher,
            InMemoryEmissionSink(),
            producer="test",
        )
    )
    return list(publisher.published)


def records(envelopes: list[ModelFloorProjectionEnvelope]) -> list[bytes]:
    return [envelope.model_dump_json().encode("utf-8") for envelope in envelopes]


def moment(value: str) -> datetime:
    return datetime.fromisoformat(value)
