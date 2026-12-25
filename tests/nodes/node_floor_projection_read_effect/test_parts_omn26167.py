# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The floor's readers take a one-record pass unchanged and assemble a parted one (OMN-26167 AC4)."""

from __future__ import annotations

import asyncio

import pytest

from omnimarket.handlers.floor_projection import InMemorySnapshotSource
from omnimarket.models.floor_projection import (
    ModelFloorProjectionEntry,
    ModelFloorProjectionReadOverlay,
)
from omnimarket.nodes.node_floor_projection_read_effect.handlers import (
    FloorProjectionReadPass,
    HandlerFloorProjectionSnapshotRead,
)
from tests.nodes.node_integration_reading_publish_effect.large_batch import (
    LARGE_COUNT,
    batch,
    publish,
    records,
)

pytestmark = pytest.mark.unit

TOPIC = "onex.snapshot.projection.floor-integration.v1"  # onex-topic-allow: the topic the reader contract names
OVERLAY = ModelFloorProjectionReadOverlay.model_validate(
    {
        "bus": "inmemory",
        "read_window_s": 1,
        "projections": {"integration": {"topic": TOPIC, "max_age_s": 3600}},
    }
)


def _entry(held: list[bytes]) -> ModelFloorProjectionEntry:
    reader = FloorProjectionReadPass(
        source=InMemorySnapshotSource({TOPIC: held}), overlay=OVERLAY
    )
    return asyncio.run(reader.handle()).entries["integration"]


def test_a_one_record_pass_reads_with_its_payload_unchanged() -> None:
    (only,) = publish(batch(3))

    entry = _entry(records([only]))

    assert entry.status == "read"
    assert entry.payload == only.payload


def test_a_parted_pass_reads_whole_and_an_incomplete_one_reads_unread() -> None:
    parts = records(publish(batch(LARGE_COUNT)))

    whole = _entry(parts)
    short = _entry(parts[:-1])

    assert whole.status == "read"
    assert whole.payload is not None
    assert len(whole.payload["rows"]) == LARGE_COUNT
    assert short.status == "unread"
    assert "incomplete" in short.reason


def test_the_delivered_reader_holds_parts_until_every_one_arrived() -> None:
    published = publish(batch(LARGE_COUNT))
    assert len(published) > 1
    handler = HandlerFloorProjectionSnapshotRead(overlay=OVERLAY)

    answers = [handler.handle(envelope) for envelope in published]

    assert [answer.status for answer in answers[:-1]] == ["unread"] * (
        len(published) - 1
    )
    assert answers[-1].status == "read"
    assert answers[-1].payload is not None
    assert len(answers[-1].payload["rows"]) == LARGE_COUNT
