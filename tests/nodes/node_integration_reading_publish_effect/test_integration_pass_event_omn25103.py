# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""Tests for OMN-25103 integration pass event publishing."""

from __future__ import annotations

import asyncio
import io
import sys
from datetime import timedelta
from importlib import resources
from pathlib import Path
from typing import Any

import pytest

from omnimarket.handlers.emission_sink import InMemoryEmissionSink
from omnimarket.handlers.floor_projection import InMemorySnapshotSource
from omnimarket.models.floor_projection import ModelFloorProjectionEnvelope
from omnimarket.models.integration_reading import ModelIntegrationProjection
from omnimarket.nodes.node_floor_owner_map_publish_effect.handlers import (
    InMemoryEnvelopePublisher,
)
from omnimarket.nodes.node_integration_projection_compute.handlers import (
    HandlerIntegrationProjection,
)
from omnimarket.nodes.node_integration_reading_publish_effect import (
    runtime_integration_reading_publish as runtime,
)
from tests.nodes.node_integration_reading_publish_effect.test_integration_reading_publish import (
    EXAMPLE,
    NODE,
    OVERLAY,
    _batch,
    _contract,
)

EVENT_TOPIC: str = "onex.evt.omnimarket.floor-integration-pass.v1"


def test_publisher_emits_integration_pass_event() -> None:
    contract: Any = _contract(NODE)
    assert EVENT_TOPIC in contract["event_bus"]["publish_topics"]
    assert contract["runtime"]["event_topic"] == EVENT_TOPIC

    snapshot = InMemoryEnvelopePublisher()
    event = InMemoryEnvelopePublisher()

    asyncio.run(
        runtime.run(
            _batch(),
            OVERLAY,
            snapshot,
            InMemoryEmissionSink(),
            producer="pass",
            event_publisher=event,
        )
    )

    assert len(snapshot.published) == 1
    assert len(event.published) == 1
    assert snapshot.published[0].payload == event.published[0].payload
    assert snapshot.published[0].as_of == event.published[0].as_of


@pytest.mark.parametrize("incremental", [False, True], ids=["full", "incremental"])
def test_publisher_cli_publishes_the_pass_on_both_topics(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, incremental: bool
) -> None:
    publishers: dict[str, InMemoryEnvelopePublisher] = {}

    def build_publisher(
        overlay: Any, env: Any, topic: str
    ) -> InMemoryEnvelopePublisher:
        publisher = InMemoryEnvelopePublisher()
        publishers[topic] = publisher
        return publisher

    monkeypatch.setattr(runtime, "build_publisher", build_publisher)
    monkeypatch.setenv("ONEX_FLOOR_INTEGRATION_OVERLAY", str(tmp_path / "overlay.yaml"))
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(tmp_path / "no-roots"))
    (tmp_path / "overlay.yaml").write_text(EXAMPLE, encoding="utf-8")

    topic = _contract(NODE)["runtime"]["topic"]
    batch = _batch()
    previous = HandlerIntegrationProjection().handle(batch)
    expected_rows = previous.rows
    argv = ["--home", str(tmp_path)]
    if incremental:
        read_overlay = tmp_path / "read.yaml"
        read_overlay.write_text(
            resources.files("omnimarket.nodes.node_floor_projection_read_effect")
            .joinpath("overlay.example.yaml")
            .read_text(encoding="utf-8"),
            encoding="utf-8",
        )
        monkeypatch.setenv("ONEX_FLOOR_PROJECTION_OVERLAY", str(read_overlay))
        held = ModelFloorProjectionEnvelope(
            projection_id=OVERLAY.projection_id,
            as_of=previous.as_of,
            producer="previous pass",
            payload=previous.model_dump(mode="json"),
        )
        source = InMemorySnapshotSource({topic: [held.model_dump_json().encode()]})
        monkeypatch.setattr(runtime, "build_source", lambda *_: source)

        key, row = next(iter(previous.rows.items()))
        read_at = batch.as_of + timedelta(minutes=1)
        fresh = row.model_copy(update={"read_at": read_at})
        batch = batch.model_copy(update={"as_of": read_at, "readings": (fresh,)})
        expected_rows = {**expected_rows, key: fresh}
        argv.append("--incremental")

    monkeypatch.setattr(sys, "stdin", io.StringIO(batch.model_dump_json()))
    assert runtime.main(argv) == 0
    assert publishers.keys() == {topic, EVENT_TOPIC}
    (snapshot,) = publishers[topic].published
    (event,) = publishers[EVENT_TOPIC].published
    assert snapshot.payload == event.payload
    assert (
        ModelIntegrationProjection.model_validate(snapshot.payload).rows
        == expected_rows
    )


def test_publisher_without_event_publisher_publishes_only_the_snapshot() -> None:
    snapshot = InMemoryEnvelopePublisher()

    asyncio.run(
        runtime.run(
            _batch(),
            OVERLAY,
            snapshot,
            InMemoryEmissionSink(),
            producer="pass",
        )
    )

    assert len(snapshot.published) == 1
