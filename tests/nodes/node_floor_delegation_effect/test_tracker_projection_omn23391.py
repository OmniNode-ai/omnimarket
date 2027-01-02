# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-23391: the delegation tracker is published as a bus projection, stamped with the time it was built."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Mapping
from pathlib import Path

import pytest
import yaml

from omnimarket.handlers.floor_projection import (
    InMemorySnapshotSource,
    fold_publications,
)
from omnimarket.models.floor_projection import (
    ModelFloorProjectionEnvelope,
    ModelFloorProjectionPublishOverlay,
    ModelFloorProjectionReadOverlay,
)
from omnimarket.nodes.node_floor_delegation_effect.handlers.handler_floor_delegation import (
    HandlerFloorDelegation,
)
from omnimarket.nodes.node_floor_delegation_effect.models.model_floor_delegation import (
    ModelFloorDelegationRequest,
    ModelFloorDelegationResult,
)
from omnimarket.nodes.node_floor_projection_read_effect.handlers.floor_projection_read_pass import (
    FloorProjectionReadPass,
)

from .support import NOW, RT, FakeRunner, write_home

pytestmark = pytest.mark.unit

TOPIC = "onex.snapshot.projection.delegation-tracker.v1"
NODES = Path(__file__).resolve().parents[3] / "src" / "omnimarket" / "nodes"


def _yaml(node: str, name: str) -> dict[str, object]:
    loaded = yaml.safe_load((NODES / node / name).read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def _granted(contract: Mapping[str, object]) -> set[str]:
    grants = contract["broker_acl_grants"]
    assert isinstance(grants, list)
    return {
        g["operation"]
        for entry in grants
        for g in entry["grants"]
        if g["name"] == TOPIC
    }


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
    contract = _yaml("node_floor_delegation_effect", "contract.yaml")
    assert TOPIC in [event["topic"] for event in contract["published_events"]]
    assert contract["runtime"]["publish"]["topic"] == TOPIC
    assert _granted(contract) == {"WRITE", "DESCRIBE"}


def test_the_topic_is_declared_by_the_reader() -> None:
    contract = _yaml("node_floor_projection_read_effect", "contract.yaml")
    assert TOPIC in contract["snapshot_reads"]
    assert _granted(contract) == {"READ", "DESCRIBE"}


def test_the_reader_takes_the_published_tracker_from_its_example_overlay(
    tmp_path: Path,
) -> None:
    sent: list[tuple[str, bytes]] = []
    home = write_home(tmp_path / "home")
    _build(home, _env(tmp_path), sent)
    overlay = ModelFloorProjectionReadOverlay.model_validate(
        _yaml("node_floor_projection_read_effect", "overlay.example.yaml")
    )
    source = InMemorySnapshotSource({TOPIC: [raw for _, raw in sent]})

    bundle = asyncio.run(
        FloorProjectionReadPass(
            source=source, overlay=overlay, clock=lambda: NOW
        ).handle()
    )

    entry = bundle.entries["delegation_tracker"]
    assert entry.status == "read"
    assert entry.max_age_s == 900
    assert entry.payload == json.loads((home / RT.output_relpath).read_bytes())


def test_the_run_stage_keeps_what_the_publication_answered(tmp_path: Path) -> None:
    home = write_home(tmp_path / "home")

    async def refuse(*args: object) -> bool:
        return False

    result = HandlerFloorDelegation(
        runtime=RT,
        run=FakeRunner({}),
        clock=lambda: NOW,
        environ=_env(tmp_path),
        publish=refuse,
    ).handle(ModelFloorDelegationRequest(stage="run", home=str(home)))

    assert result.stage == "run"
    assert result.projection == "not published"
