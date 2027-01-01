# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The projection reader's bundle holding the delegation tracker, as the publish tests write it (OMN-23391)."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from omnimarket.models.floor_projection import (
    ModelFloorProjectionBundle,
    ModelFloorProjectionEntry,
)

BUNDLE_RELPATH = ".onex_state/floor-projection/projection-reads.json"
TRACKER_FILE_RELPATH = ".claude_scratch/factory-floor/delegation-tracker.json"


def write_tracker_bundle(
    home: Path, payload: Mapping[str, Any], *, as_of: datetime | None = None
) -> None:
    """One read of the ``delegation_tracker`` projection with a 900 s bound; ``as_of`` defaults to now."""
    now = datetime.now(UTC)
    entry = ModelFloorProjectionEntry(
        projection_id="delegation_tracker",
        status="read",
        max_age_s=900,
        read_at=now,
        as_of=as_of or now,
        producer="node_floor_delegation_effect",
        payload=dict(payload),
    )
    path = home / BUNDLE_RELPATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        ModelFloorProjectionBundle(
            read_at=now, entries={"delegation_tracker": entry}
        ).model_dump_json(),
        encoding="utf-8",
    )
