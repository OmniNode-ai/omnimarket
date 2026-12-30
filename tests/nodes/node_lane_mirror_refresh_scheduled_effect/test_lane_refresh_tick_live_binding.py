# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The tick checks its window before reading, binds the read to the projection read binding, and fails typed at read time without a binding (OMN-17541)."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import pytest
from omnibase_infra.runtime.models.model_runtime_tick import ModelRuntimeTick
from pydantic import SecretStr

from omnimarket.nodes.node_lane_mirror_refresh_scheduled_effect.adapters.projection_lane_receipt_reader import (
    LaneReceiptReadError,
)
from omnimarket.nodes.node_lane_mirror_refresh_scheduled_effect.handlers import (
    handler_lane_refresh_schedule as mod,
)
from omnimarket.nodes.node_lane_mirror_refresh_scheduled_effect.models.model_lane_refresh import (
    ModelLaneReceipt,
)
from omnimarket.projection.runner import ModelProjectionRuntimeBinding

pytestmark = pytest.mark.unit

DAY = datetime(2026, 12, 13, tzinfo=UTC)


def tick(now: datetime) -> ModelRuntimeTick:
    return ModelRuntimeTick(
        tick_id=uuid4(),
        now=now,
        scheduled_at=now,
        sequence_number=1,
        correlation_id=uuid4(),
        scheduler_id="test",
        tick_interval_ms=1000,
    )


@pytest.mark.parametrize("hour", [0, 5, 8, 12, 23])
def test_no_receipt_read_outside_the_window(hour: int) -> None:
    reads: list[str] = []

    def read(lane: str) -> tuple[ModelLaneReceipt, ...]:
        reads.append(lane)
        raise AssertionError("read outside the window")

    now = DAY.replace(hour=hour, minute=45 if hour == 8 else 0)
    assert mod.HandlerLaneRefreshTick(read_receipts=read).handle(tick(now)) is None
    assert reads == []


def test_the_read_happens_inside_the_window() -> None:
    reads: list[str] = []

    def read(lane: str) -> tuple[ModelLaneReceipt, ...]:
        reads.append(lane)
        return ()

    now = DAY.replace(hour=6, minute=40)
    command = mod.HandlerLaneRefreshTick(read_receipts=read).handle(tick(now))
    assert reads == ["shared"]
    assert command is not None


def test_the_live_reader_opens_over_the_projection_read_binding(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    binding = ModelProjectionRuntimeBinding(
        kafka_bootstrap_servers="b:9092",
        kafka_consumer_group="g",
        database_url=SecretStr("postgresql://u:p@h:5432/d"),
        source="overlay:test",
    )
    monkeypatch.setattr(mod, "resolve_projection_read_binding", lambda: binding)
    monkeypatch.setattr(
        mod,
        "build_tenant_row_query",
        lambda *_a, **_k: pytest.fail("the delegation eval reader must not be used"),
        raising=False,
    )
    reader = mod.open_projection_reader()
    assert type(reader).__name__ == "PostgresReadDatabaseAdapter"


def test_construction_succeeds_and_a_read_in_the_window_fails_typed_without_a_binding(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(mod, "resolve_projection_read_binding", lambda: None)
    handler = mod.HandlerLaneRefreshTick()
    assert handler.handle(tick(DAY.replace(hour=12))) is None
    with pytest.raises(
        LaneReceiptReadError, match="unopenable-LaneReceiptBindingError"
    ) as raised:
        handler.handle(tick(DAY.replace(hour=6, minute=40)))
    assert isinstance(raised.value.__cause__, mod.LaneReceiptBindingError)
