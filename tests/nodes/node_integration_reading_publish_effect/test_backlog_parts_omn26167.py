# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The merged-change backlog slice reads a parted pass whole or not at all (OMN-26167)."""

from __future__ import annotations

import pytest

from omnimarket.handlers.floor_projection import InMemorySnapshotSource
from omnimarket.models.floor_projection import ModelFloorProjectionReadOverlay
from omnimarket.nodes.node_merged_change_runner_read_workflow.handlers import (
    handler_backlog_slice as backlog,
)
from tests.nodes.node_integration_reading_publish_effect.large_batch import (
    LARGE_COUNT,
    TOPIC,
    batch,
    publish,
    records,
)

pytestmark = pytest.mark.unit

CFG = {
    "backlog": {"topic": TOPIC, "projection_id": "integration", "group_prefix": "test"}
}


def _rows(monkeypatch: pytest.MonkeyPatch, held: list[bytes]) -> object:
    monkeypatch.setattr(
        backlog, "build_source", lambda *_a: InMemorySnapshotSource({TOPIC: held})
    )
    overlay = ModelFloorProjectionReadOverlay.model_validate(
        {
            "bus": "inmemory",
            "read_window_s": 1,
            "projections": {"integration": {"topic": TOPIC, "max_age_s": 3600}},
        }
    )
    return backlog.projection_rows(CFG, overlay, {})


def test_backlog_reads_a_whole_parted_pass_and_not_an_incomplete_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    parts = records(publish(batch(LARGE_COUNT)))

    whole = _rows(monkeypatch, parts)
    assert isinstance(whole, dict)
    assert len(whole) == LARGE_COUNT
    assert _rows(monkeypatch, parts[:-1]) is None
