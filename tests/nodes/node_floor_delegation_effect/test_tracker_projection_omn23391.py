# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-23391: the delegation tracker is published as a bus projection, stamped with the time it was built."""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path

import pytest
import yaml

from omnimarket.handlers.floor_projection import fold_publications
from omnimarket.models.floor_projection import (
    ModelFloorProjectionEnvelope,
    ModelFloorProjectionPublishOverlay,
)
from omnimarket.nodes.node_floor_delegation_effect.handlers.handler_floor_delegation import (
    HandlerFloorDelegation,
)
from omnimarket.nodes.node_floor_delegation_effect.models.model_floor_delegation import (
    ModelFloorDelegationRequest,
    ModelFloorDelegationResult,
)

from .support import NOW, RT, write_home

pytestmark = pytest.mark.unit

TOPIC = "onex.snapshot.projection.delegation-tracker.v1"


def _env(tmp_path: Path) -> dict[str, str]:
    overlay = tmp_path / "tracker-projection.yaml"
    overlay.write_text(
        yaml.safe_dump(
            {
                "bus": "kafka",
                "kafka_bootstrap": "broker.invalid:9092",
                "projection_id": "delegation_tracker",
            }
        ),
        encoding="utf-8",
    )
    return {"ONEX_FLOOR_DELEGATION_PROJECTION_OVERLAY": str(overlay)}


def _build(
    home: Path,
    env: Mapping[str, str],
    sent: list[tuple[str, bytes]],
    *,
    fail: bool = False,
) -> ModelFloorDelegationResult:
    async def send(
        overlay: ModelFloorProjectionPublishOverlay,
        environ: Mapping[str, str],
        topic: str,
        envelope: ModelFloorProjectionEnvelope,
    ) -> bool:
        if fail:
            raise ConnectionError("broker down")
        sent.append((topic, envelope.model_dump_json().encode()))
        return True

    return HandlerFloorDelegation(
        runtime=RT, clock=lambda: NOW, environ=env, publish=send
    ).handle(ModelFloorDelegationRequest(stage="build", home=str(home)))


def test_the_tracker_is_published_with_the_time_it_was_built(tmp_path: Path) -> None:
    home = write_home(tmp_path / "home")
    sent: list[tuple[str, bytes]] = []

    result = _build(home, _env(tmp_path), sent)

    assert result.projection == "published"
    assert {topic for topic, _ in sent} == {TOPIC} == {RT.publish.topic}
    held = fold_publications([raw for _, raw in sent], "delegation_tracker").envelope
    assert held is not None
    assert held.as_of == NOW
    assert held.payload == json.loads((home / RT.output_relpath).read_bytes())


def test_no_publish_overlay_publishes_nothing_and_still_writes(tmp_path: Path) -> None:
    home = write_home(tmp_path / "home")
    sent: list[tuple[str, bytes]] = []

    result = _build(home, {}, sent)

    assert result.ok
    assert result.projection.startswith("not configured")
    assert sent == []
    assert (home / RT.output_relpath).is_file()


def test_a_refusing_bus_is_named_and_the_tracker_is_still_written(
    tmp_path: Path,
) -> None:
    home = write_home(tmp_path / "home")

    result = _build(home, _env(tmp_path), [], fail=True)

    assert result.ok
    assert result.projection.startswith("not published (ConnectionError")
    assert (home / RT.output_relpath).is_file()


def test_the_topic_is_declared_by_the_producer() -> None:
    contract = yaml.safe_load(
        (
            Path(__file__).resolve().parents[3]
            / "src/omnimarket/nodes/node_floor_delegation_effect/contract.yaml"
        ).read_text(encoding="utf-8")
    )
    assert TOPIC in [event["topic"] for event in contract["published_events"]]
    assert contract["runtime"]["publish"]["topic"] == TOPIC
