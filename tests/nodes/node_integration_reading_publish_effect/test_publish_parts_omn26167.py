# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A pass over the producer's request limit is published in size-bounded parts (OMN-26167)."""

from __future__ import annotations

import asyncio
from importlib import resources
from typing import Any

import pytest
import yaml
from omnibase_infra.event_bus.models.config import ModelKafkaEventBusConfig

from omnimarket.handlers.floor_projection import (
    InMemorySnapshotSource,
    publish_envelope,
)
from omnimarket.nodes.node_integration_projection_compute.handlers import (
    HandlerIntegrationProjection,
)
from omnimarket.nodes.node_integration_reading_publish_effect import (
    runtime_integration_reading_publish as runtime,
)
from tests.nodes.node_integration_reading_publish_effect.large_batch import (
    LARGE_COUNT,
    TOPIC,
    batch,
    publish,
    records,
)

pytestmark = pytest.mark.unit


def _runtime_block() -> dict[str, Any]:
    text = (
        resources.files("omnimarket.nodes.node_integration_reading_publish_effect")
        .joinpath("contract.yaml")
        .read_text()
    )
    return dict(yaml.safe_load(text)["runtime"])


def _headroom() -> int:
    return int(_runtime_block()["envelope_headroom_bytes"])


def test_every_record_of_a_large_pass_is_under_the_limit_and_names_its_part() -> None:
    """AC1."""
    large = batch(LARGE_COUNT)
    single = HandlerIntegrationProjection().handle(large).model_dump_json()
    assert len(single.encode()) > 1_100_000
    published = publish(large)

    bound = ModelKafkaEventBusConfig.default().max_request_size - _headroom()
    assert len(published) > 1
    assert all(len(record) <= bound for record in records(published))
    assert len({envelope.batch_id for envelope in published}) == 1
    assert [envelope.chunk_index for envelope in published] == list(
        range(len(published))
    )
    assert {envelope.chunk_total for envelope in published} == {len(published)}


def test_the_configured_limit_sets_the_number_of_parts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """AC2."""
    large = batch(LARGE_COUNT)
    monkeypatch.setenv("KAFKA_MAX_REQUEST_SIZE", "1000000")
    wide = publish(large)
    monkeypatch.setenv("KAFKA_MAX_REQUEST_SIZE", "300000")
    narrow = publish(large)

    assert len(narrow) > len(wide) > 1
    assert all(len(record) <= 300000 - _headroom() for record in records(narrow))


@pytest.mark.parametrize("compacted", [True, False])
def test_parts_are_keyed_apart_only_on_the_snapshot_topic(compacted: bool) -> None:
    runtime_block = _runtime_block()
    topic = runtime_block["topic" if compacted else "event_topic"]
    published = publish(batch(LARGE_COUNT))
    keys: list[bytes] = []

    class Bus:
        async def publish(self, topic: str, key: bytes, value: bytes) -> None:
            keys.append(key)

    for envelope in published:
        asyncio.run(publish_envelope(Bus(), topic, envelope))

    assert len(set(keys)) == (len(published) if compacted else 1)


def test_a_pass_that_fits_keeps_its_one_record_form() -> None:
    (only,) = publish(batch(3))

    assert set(only.model_dump(mode="json")) == {
        "projection_id",
        "as_of",
        "producer",
        "payload",
    }


def test_the_incremental_publisher_retains_every_reading_of_a_parted_pass() -> None:
    held = InMemorySnapshotSource({TOPIC: records(publish(batch(LARGE_COUNT)))})

    merged = asyncio.run(
        runtime.retain_previous_readings(
            batch(1, as_of="2026-11-20T12:47:56Z"),
            held,
            topic=TOPIC,
            projection_id="integration",
        )
    )

    rows = HandlerIntegrationProjection().handle(merged).rows
    assert len(rows) == LARGE_COUNT


def test_the_incremental_publisher_refuses_an_incomplete_pass() -> None:
    parts = records(publish(batch(LARGE_COUNT)))
    held = InMemorySnapshotSource({TOPIC: parts[:-1]})

    with pytest.raises(ValueError, match="incomplete"):
        asyncio.run(
            runtime.retain_previous_readings(
                batch(1), held, topic=TOPIC, projection_id="integration"
            )
        )
