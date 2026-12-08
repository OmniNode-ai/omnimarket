# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""OMN-25103: the integration pass event reaches the broker the projection writer reads.

On dev the hourly pass published both topics to the one broker its overlay names (the floor's
snapshot broker), so the pass topic held no record on the dev lane's broker and the dormant
projection writer never woke. The overlay may now name the event's broker on its own.
"""

from __future__ import annotations

import io
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from omnimarket.models.floor_projection import ModelFloorProjectionPublishOverlay
from omnimarket.nodes.node_floor_owner_map_publish_effect.handlers import (
    InMemoryEnvelopePublisher,
)
from omnimarket.nodes.node_integration_reading_publish_effect import (
    runtime_integration_reading_publish as runtime,
)
from tests.nodes.node_integration_reading_publish_effect.test_integration_reading_publish import (
    NODE,
    _batch,
    _contract,
)

EVENT_TOPIC: str = "onex.evt.omnimarket.floor-integration-pass.v1"
SNAPSHOT_BROKER: str = "snapshot-broker.example:9092"


def _overlay_text(**extra: Any) -> str:
    return yaml.safe_dump(
        {
            "bus": "kafka",
            "bus_lane": "dev",
            "kafka_bootstrap": SNAPSHOT_BROKER,
            "projection_id": "integration",
            **extra,
        }
    )


def _run_main(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, overlay_text: str
) -> dict[str, ModelFloorProjectionPublishOverlay]:
    seen: dict[str, ModelFloorProjectionPublishOverlay] = {}

    def build_publisher(
        overlay: ModelFloorProjectionPublishOverlay, env: Any, topic: str
    ) -> InMemoryEnvelopePublisher:
        seen[topic] = overlay
        return InMemoryEnvelopePublisher()

    monkeypatch.setattr(runtime, "build_publisher", build_publisher)
    monkeypatch.setenv("ONEX_FLOOR_INTEGRATION_OVERLAY", str(tmp_path / "overlay.yaml"))
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(tmp_path / "no-roots"))
    (tmp_path / "overlay.yaml").write_text(overlay_text, encoding="utf-8")
    monkeypatch.setattr(sys, "stdin", io.StringIO(_batch().model_dump_json()))
    assert runtime.main(["--home", str(tmp_path)]) == 0
    return seen


def test_event_goes_to_the_broker_the_overlay_names_for_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    seen = _run_main(
        monkeypatch,
        tmp_path,
        _overlay_text(event_bus_lane="dev", event_kafka_bootstrap=None),
    )
    snapshot_topic = _contract(NODE)["runtime"]["topic"]

    snapshot = seen[snapshot_topic]
    assert snapshot.kafka_bootstrap == SNAPSHOT_BROKER

    event = seen[EVENT_TOPIC]
    assert event.bus == "kafka"
    assert event.bus_lane == "dev"
    assert event.kafka_bootstrap is None


def test_event_goes_to_the_lane_broker_when_the_overlay_names_a_lane_and_a_bootstrap(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The deployed overlay names bus_lane dev and the floor's bootstrap; the writer reads the lane's broker."""
    seen = _run_main(monkeypatch, tmp_path, _overlay_text())

    event = seen[EVENT_TOPIC]
    assert event.bus_lane == "dev"
    assert event.kafka_bootstrap is None
    snapshot = seen[_contract(NODE)["runtime"]["topic"]]
    assert snapshot.kafka_bootstrap == SNAPSHOT_BROKER


def test_event_follows_the_bootstrap_when_the_overlay_names_no_lane(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    seen = _run_main(
        monkeypatch,
        tmp_path,
        yaml.safe_dump(
            {
                "bus": "kafka",
                "kafka_bootstrap": SNAPSHOT_BROKER,
                "projection_id": "integration",
            }
        ),
    )

    event = seen[EVENT_TOPIC]
    assert event.kafka_bootstrap == SNAPSHOT_BROKER


def test_an_event_broker_needs_a_kafka_bus() -> None:
    kept = ModelFloorProjectionPublishOverlay.model_validate(
        {
            "bus": "kafka",
            "bus_lane": "dev",
            "event_bus_lane": "dev",
            "projection_id": "integration",
        }
    )
    assert kept.for_event().bus_lane == "dev"
    with pytest.raises(ValidationError):
        ModelFloorProjectionPublishOverlay.model_validate(
            {"bus": "inmemory", "event_bus_lane": "dev", "projection_id": "integration"}
        )
