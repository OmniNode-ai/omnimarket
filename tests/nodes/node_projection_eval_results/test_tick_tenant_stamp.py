# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27523: a runtime tick whose envelope tenant stamp is no uuid still republishes, it never throws."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_projection_eval_results.models.model_eval_projection_io import (
    TOPIC_SNAPSHOT,
    TOPIC_TICK,
)
from omnimarket.projection.runner import MessageMeta
from tests.nodes.node_projection_eval_results.support import MemoryStore, make_writer

pytestmark = pytest.mark.unit
FIXTURE = (
    Path(__file__).resolve().parents[2]
    / "fixtures"
    / "eval_results"
    / "runtime_tick_house_tenant_stamp.json"
)


async def test_a_recorded_tick_with_a_slug_tenant_stamp_republishes_on_the_lane_tenant() -> (
    None
):
    payload: dict[str, Any] = json.loads(FIXTURE.read_text())["payload"]
    assert payload["_tenant_id"] == "omninode"
    writer, published = make_writer(MemoryStore())
    outcome = await writer._project(
        TOPIC_TICK,
        payload,
        MessageMeta(partition=0, offset=0, fallback_id="", topic=TOPIC_TICK),
    )
    assert outcome["snapshot"]["published"] is True
    ((topic, snapshot),) = published
    assert topic == TOPIC_SNAPSHOT
    assert snapshot["published_at"] == "2026-11-09T12:05:00Z"
