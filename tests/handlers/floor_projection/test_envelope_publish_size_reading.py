# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Every floor projection publication states its size, the producer limit and the share used (OMN-26167 AC6)."""

from __future__ import annotations

import contextlib
import logging
import re
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

import pytest
from aiokafka.record.default_records import DefaultRecordBatchBuilder
from omnibase_infra.errors import EventPayloadTooLargeError
from omnibase_infra.event_bus.event_bus_kafka import EventBusKafka
from omnibase_infra.event_bus.models.config import ModelKafkaEventBusConfig
from omnibase_infra.handlers.kafka_publish_headers import (
    headers_for_unheadered_publish,
)

from omnimarket.handlers.floor_projection import envelope_publisher
from omnimarket.models.floor_projection import (
    ModelFloorEmissionsOverlay,
    ModelFloorProjectionEnvelope,
    ModelFloorProjectionPublishOverlay,
)
from omnimarket.models.overlay_store import ModelOverlayStoreReadOverlay
from omnimarket.nodes.node_floor_emissions_publish_effect import (
    runtime_floor_emissions_publish as emissions_runtime,
)
from omnimarket.nodes.node_floor_owner_map_publish_effect import (
    runtime_floor_owner_map_publish as owner_map_runtime,
)
from omnimarket.nodes.node_integration_reading_publish_effect.handlers import (
    handler_integration_reading_publish_requested as integration_handler,
)
from omnimarket.nodes.node_overlay_store_read_effect import (
    runtime_overlay_store_tick as tick_runtime,
)

pytestmark = pytest.mark.unit

TOPIC = "onex.snapshot.projection.floor-integration.v1"
LOGGER = envelope_publisher.__name__


class _Bus:
    """A started bus that records what it was handed; its config is the real Kafka bus config."""

    def __init__(self, limit: int, *, refuse: bool = False) -> None:
        self.config = ModelKafkaEventBusConfig(
            bootstrap_servers="localhost:1", max_request_size=limit
        )
        self.refuse = refuse
        self.sent: list[tuple[str, bytes, bytes]] = []
        self.stated_at_send = ""
        self.capsys: pytest.CaptureFixture[str] | None = None

    async def publish(self, topic: str, key: bytes, value: bytes) -> None:
        if self.capsys is not None:
            self.stated_at_send = self.capsys.readouterr().err
        if self.refuse:
            raise EventPayloadTooLargeError(
                "payload too large",
                payload_size_bytes=len(value),
                max_request_size_bytes=self.config.max_request_size,
                topic=topic,
            )
        self.sent.append((topic, key, value))


def _envelope(size: int = 2_000) -> ModelFloorProjectionEnvelope:
    return ModelFloorProjectionEnvelope(
        projection_id="integration",
        as_of=datetime(2026, 12, 23, 6, 6, tzinfo=UTC),
        producer="test",
        payload={"fill": "x" * size},
    )


def _producer_size(bus: _Bus, topic: str, key: bytes, value: bytes) -> int:
    """The size aiokafka measures, over the headers the real Kafka bus puts on the record."""
    kafka = EventBusKafka(config=bus.config)
    headers = headers_for_unheadered_publish(
        topic,
        value,
        environment=bus.config.environment,
        minted_identity_topics={topic},
    )
    return DefaultRecordBatchBuilder.estimate_size_in_bytes(
        key, value, kafka._model_headers_to_kafka(headers)
    )


def _stated(text: str) -> tuple[int, int, str]:
    match = re.search(r"(\d+) of (\d+) bytes \(share ([\d.]+)\)", text)
    assert match, f"no size statement in {text!r}"
    return int(match[1]), int(match[2]), match[3]


@pytest.mark.asyncio
async def test_size_limit_and_share_are_stated_before_the_send(
    capsys: pytest.CaptureFixture[str],
) -> None:
    bus = _Bus(100_000)
    bus.capsys = capsys

    await envelope_publisher.publish_envelope(bus, TOPIC, _envelope())

    topic, key, value = bus.sent[0]
    size, limit, share = _stated(bus.stated_at_send)
    assert abs(size - _producer_size(bus, topic, key, value)) <= 8
    assert size > len(value) + len(key)
    assert limit == 100_000
    assert share == f"{size / limit:.3f}"


@pytest.mark.asyncio
async def test_the_limit_is_the_bus_configs(
    capsys: pytest.CaptureFixture[str],
) -> None:
    for configured in (50_000, 80_000):
        await envelope_publisher.publish_envelope(_Bus(configured), TOPIC, _envelope())
        assert _stated(capsys.readouterr().err)[1] == configured


@pytest.mark.asyncio
async def test_above_the_share_warns_naming_the_three_and_below_does_not(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        await envelope_publisher.publish_envelope(
            _Bus(1_000_000), TOPIC, _envelope(), size_warning_share=0.5
        )
        assert not [r for r in caplog.records if r.name == LOGGER]
        await envelope_publisher.publish_envelope(
            _Bus(4_000), TOPIC, _envelope(), size_warning_share=0.5
        )
    (warning,) = [r for r in caplog.records if r.name == LOGGER]
    assert _stated(warning.getMessage())[1] == 4_000


@pytest.mark.asyncio
async def test_a_refusal_names_size_limit_and_share() -> None:
    bus = _Bus(1_024, refuse=True)

    with pytest.raises(EventPayloadTooLargeError) as refused:
        await envelope_publisher.publish_envelope(bus, TOPIC, _envelope())

    size, limit, share = _stated(str(refused.value))
    assert limit == 1_024
    assert size > 2_000
    assert share == f"{size / limit:.3f}"


def _opening(bus: _Bus) -> Any:
    @contextlib.asynccontextmanager
    async def opened(**_: Any) -> AsyncIterator[_Bus]:
        yield bus

    return opened


async def _through_publish_with_overlay(share: float) -> None:
    await envelope_publisher.publish_with_overlay(
        ModelFloorProjectionPublishOverlay(
            bus="kafka",
            bus_lane="dev",
            projection_id="integration",
            size_warning_share=share,
        ),
        {},
        TOPIC,
        _envelope(),
    )


async def _through_owner_map(share: float) -> None:
    publisher = owner_map_runtime.build_publisher(
        ModelFloorProjectionPublishOverlay(
            bus="kafka",
            bus_lane="dev",
            projection_id="integration",
            size_warning_share=share,
        ),
        {},
        TOPIC,
    )
    await publisher.publish(_envelope())


async def _through_emissions(share: float) -> None:
    publisher = emissions_runtime.build_publisher(
        ModelFloorEmissionsOverlay(
            bus="kafka",
            bus_lane="dev",
            read_window_s=1,
            projection_id="integration",
            snapshot_topic=TOPIC,
            emission_topics=("onex.evt.example.v1",),
            window_hours=1,
            max_events=1,
            size_warning_share=share,
        ),
        {},
    )
    await publisher.publish(_envelope())


async def _through_overlay_store_tick(share: float) -> None:
    await tick_runtime._publish_fleet_projection(
        # Only the fields the publication reads; the tick's kept-overlay policies play no part in it.
        ModelOverlayStoreReadOverlay.model_construct(
            bus_lane="dev",
            host_name_env="HOST_NAME",
            fleet_projection_id="fleet",
            size_warning_share=share,
        ),
        {},
        {"readings": {"fill": "x" * 2_000}},
        datetime(2026, 12, 23, tzinfo=UTC),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("module", "publish"),
    [
        (envelope_publisher, _through_publish_with_overlay),
        (owner_map_runtime, _through_owner_map),
        (emissions_runtime, _through_emissions),
        (tick_runtime, _through_overlay_store_tick),
    ],
)
async def test_every_caller_states_the_size_and_passes_its_declared_share(
    module: Any,
    publish: Any,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(module, "open_lane_bus", _opening(_Bus(1_000_000)))

    with caplog.at_level(logging.WARNING, logger=LOGGER):
        await publish(1.0)
        assert _stated(capsys.readouterr().err)[1] == 1_000_000
        assert not [r for r in caplog.records if r.name == LOGGER]
        await publish(0.001)

    assert [r for r in caplog.records if r.name == LOGGER]


@pytest.mark.asyncio
async def test_the_deployed_integration_publisher_states_the_size_too(
    capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture
) -> None:
    bus = _Bus(1_000_000)
    publisher = integration_handler.RuntimeBusEnvelopePublisher(bus, TOPIC, 0.001)

    with caplog.at_level(logging.WARNING, logger=LOGGER):
        await publisher.publish(_envelope())

    assert _stated(capsys.readouterr().err)[1] == 1_000_000
    assert [r for r in caplog.records if r.name == LOGGER]
    assert bus.sent[0][:2] == (TOPIC, b"integration")
