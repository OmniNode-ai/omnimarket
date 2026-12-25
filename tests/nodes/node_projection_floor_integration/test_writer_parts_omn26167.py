# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The projection writer deletes rows a pass no longer names, so it applies only a whole pass (OMN-26167)."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_projection_floor_integration.handlers.handler_floor_integration_writer import (
    FloorIntegrationProjectionWriter,
)
from omnimarket.nodes.node_projection_floor_integration.ports.floor_integration_store import (
    SqliteFloorIntegrationStore,
)
from tests.nodes.node_integration_reading_publish_effect.large_batch import (
    LARGE_COUNT,
    batch,
    publish,
)

pytestmark = pytest.mark.unit

PASS_EVENT = "onex.evt.omnimarket.floor-integration-pass.v1"  # onex-topic-allow: declared subscribe topic


def _count(path: Path) -> int:
    with sqlite3.connect(path) as connection:
        return int(
            connection.execute(
                "SELECT COUNT(*) FROM floor_integration_rows"
            ).fetchone()[0]
        )


def test_a_pass_is_applied_only_when_every_part_arrived(tmp_path: Path) -> None:
    db_path = tmp_path / "floor.db"
    writer = FloorIntegrationProjectionWriter(
        store=SqliteFloorIntegrationStore(db_path)
    )

    def deliver(envelope: Any, offset: int) -> dict[str, Any]:
        return writer.handle(
            {
                **envelope.model_dump(mode="json"),
                "_topic": PASS_EVENT,
                "_partition": 0,
                "_offset": offset,
            }
        )

    (held,) = publish(batch(3, as_of="2026-11-20T10:47:56Z"))
    deliver(held, 0)
    parts = publish(batch(LARGE_COUNT))
    assert len(parts) > 1

    for offset, part in enumerate(parts[:-1], start=1):
        assert deliver(part, offset)["rows_upserted"] == 0
        assert _count(db_path) == 3

    assert deliver(parts[-1], len(parts))["rows_upserted"] == LARGE_COUNT
    assert _count(db_path) == LARGE_COUNT
