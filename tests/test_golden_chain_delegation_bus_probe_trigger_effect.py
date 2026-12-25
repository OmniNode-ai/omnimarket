# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Golden chain of node_delegation_bus_probe_trigger_effect: a tick in, one delegation request out, then throttled."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from omnibase_infra.runtime.models.model_runtime_tick import ModelRuntimeTick

from omnimarket.config.settings import get_settings
from omnimarket.nodes.node_delegation_bus_probe_trigger_effect.handlers.handler_delegation_bus_probe_trigger import (
    HandlerDelegationBusProbeTrigger,
)

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def lane_tenant(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(get_settings(), "onex_tenant_id", "")
    monkeypatch.setenv("ONEX_LANE_CHAIN_TENANT_IDS", str(uuid4()))


def _tick(now: datetime) -> ModelRuntimeTick:
    return ModelRuntimeTick(
        now=now,
        tick_id=uuid4(),
        sequence_number=1,
        scheduled_at=now,
        correlation_id=uuid4(),
        scheduler_id="golden",
        tick_interval_ms=1000,
    )


def test_tick_in_request_out_then_throttled() -> None:
    t0 = datetime(2026, 12, 9, 22, 30, tzinfo=UTC)
    handler = HandlerDelegationBusProbeTrigger(interval_seconds=900)
    assert handler.handle(_tick(t0)) is not None
    assert handler.handle(_tick(t0 + timedelta(seconds=1))) is None
    assert handler.handle(_tick(t0 + timedelta(seconds=900))) is not None
