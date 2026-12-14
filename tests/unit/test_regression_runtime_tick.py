# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The regression scan accepts the runtime tick the runtime publishes on its subscribed topic (OMN-26316).

The scan is bound to ``onex.intent.platform.runtime-tick.v1``; the runtime's scheduler publishes ``ModelRuntimeTick`` there
with its own fields (``tick_id``, ``sequence_number``, ``scheduled_at``, ``correlation_id``, ``scheduler_id``,
``tick_interval_ms``). A request model that forbids them refused every tick with six validation errors, dead-lettered it
and left the runtime unhealthy.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest
import yaml
from omnibase_infra.runtime.models.model_runtime_tick import ModelRuntimeTick

from omnimarket.nodes.node_delegation_check_transition_effect.models.model_regression import (
    ModelRegressionScanRequest,
)

pytestmark = pytest.mark.unit

CONTRACT = (
    Path(__file__).resolve().parents[2]
    / "src"
    / "omnimarket"
    / "nodes"
    / "node_delegation_check_transition_effect"
    / "contract.yaml"
)
NOW = datetime(2026, 12, 6, 9, 42, tzinfo=UTC)


def _tick() -> ModelRuntimeTick:
    return ModelRuntimeTick(
        now=NOW,
        tick_id=uuid4(),
        sequence_number=42,
        scheduled_at=NOW,
        correlation_id=uuid4(),
        scheduler_id="runtime-instance-001",
        tick_interval_ms=1000,
    )


def test_the_scan_is_bound_to_the_runtime_tick_topic() -> None:
    contract = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    bound = {s["operation"]: s["topic"] for s in contract["input_subscriptions"]}
    assert bound["delegation_check_regression.scan"] == contract["topics"]["scan_tick"]


def test_a_published_runtime_tick_validates_as_a_scan_request() -> None:
    tick = _tick()
    request = ModelRegressionScanRequest.model_validate(tick.model_dump(mode="json"))
    assert request.now == NOW
    assert request.write is True
    assert request.check_ids == ()
