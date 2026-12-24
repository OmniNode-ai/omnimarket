# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The newest integration pass, read from the floor_integration_rows snapshot topic.

``node_integration_reading_publish_effect`` is the one writer of an integration pass; ``node_projection_floor_integration``
projects it as one keyed row per merged change on a compacted snapshot topic. Readers (the lab fill's plan step, the
sprint closer's eligibility step) decode that topic here instead of reading a markdown file on one host, so any host that
reaches the bus reads the same pass.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

from omnimarket.handlers.container.container_bus_record_reader import (
    bind_bus_record_reader,
)
from omnimarket.handlers.floor_projection.snapshot_source import (
    BusPositionSnapshotSource,
    ProtocolSnapshotSource,
    ProtocolTopicEndReader,
)
from omnimarket.handlers.overlay_store.bus_opener import open_lane_bus


@dataclass(frozen=True)
class IntegrationPass:
    """The rows of the newest pass and how many publications could not be read as rows."""

    as_of: datetime
    rows: tuple[dict[str, object], ...]
    malformed: int = 0


def _when(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def newest_pass(publications: Sequence[bytes]) -> IntegrationPass | None:
    """The rows whose ``as_of`` is the newest on the topic (a row of an older pass the newest dropped is not read).

    None when the topic holds no readable row. A later publication of the same key replaces an earlier one.
    """
    by_key: dict[str, tuple[datetime, dict[str, object]]] = {}
    malformed = 0
    for raw in publications:
        try:
            row = json.loads(raw)["row"]
            stamp = _when(row["as_of"])
            key = str(row["key"])
            if stamp is None or not isinstance(row.get("title"), str):
                raise ValueError("row without a readable as_of or title")
        except (ValueError, KeyError, TypeError):
            malformed += 1
            continue
        by_key[key] = (stamp, dict(row))
    if not by_key:
        return None
    newest = max(stamp for stamp, _ in by_key.values())
    rows = tuple(row for stamp, row in by_key.values() if stamp == newest)
    return IntegrationPass(newest, rows, malformed)


def read_integration_publications(
    *,
    topic: str,
    bus_lane: str | None,
    kafka_bootstrap: str | None,
    root: Path | None,
    window_s: float,
    source: ProtocolSnapshotSource | None = None,
) -> Sequence[bytes]:
    """Every publication the topic holds, read once within ``window_s`` (a broker that cannot be reached raises)."""
    reader = source or BusPositionSnapshotSource(
        open_bus=lambda: open_lane_bus(
            bus="kafka",
            lane=None if kafka_bootstrap else bus_lane,
            kafka_bootstrap=kafka_bootstrap,
            root=root,
        ),
        reader_of=lambda bus: cast(
            "ProtocolTopicEndReader", bind_bus_record_reader(bus)
        ),
        timeout_s=window_s,
    )
    return asyncio.run(_read(reader, topic))


async def _read(reader: ProtocolSnapshotSource, topic: str) -> Sequence[bytes]:
    return await reader.publications(topic)


__all__ = ["IntegrationPass", "newest_pass", "read_integration_publications"]
