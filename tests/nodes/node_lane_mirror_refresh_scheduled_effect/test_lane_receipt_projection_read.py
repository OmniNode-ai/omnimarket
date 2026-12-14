# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The tick reads the day's receipts through the projection reader; a failed read never reads as 'no receipt' (OMN-17541)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from omnibase_infra.runtime.models.model_runtime_tick import ModelRuntimeTick

from omnimarket.nodes.node_lane_mirror_refresh_scheduled_effect.handlers.handler_lane_ground_state_line import (
    HandlerLaneGroundStateLine,
)
from omnimarket.nodes.node_lane_mirror_refresh_scheduled_effect.handlers.handler_lane_receipt_projection_read import (
    LaneReceiptReadError,
    ProjectionLaneReceiptReader,
)
from omnimarket.nodes.node_lane_mirror_refresh_scheduled_effect.handlers.handler_lane_refresh_schedule import (
    HandlerLaneRefreshTick,
    load_schedule,
)
from omnimarket.nodes.node_lane_mirror_refresh_scheduled_effect.models.model_lane_refresh import (
    EnumReceiptState,
)
from omnimarket.nodes.node_lane_mirror_refresh_scheduled_effect.models.model_lane_refresh_tick_request import (
    ModelLaneGroundStateRequest,
)

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 13, 6, 40, tzinfo=UTC)


class FakeQuery:
    def __init__(self, rows: list[dict[str, object]] | Exception) -> None:
        self.rows = rows
        self.calls: list[tuple[str, dict[str, object] | None]] = []
        self.closed = False

    def query(
        self,
        table: str,
        filters: dict[str, object] | None = None,
        *,
        order_by: str | None = None,
        descending: bool = False,
        limit: int | None = None,
    ) -> list[dict[str, object]]:
        self.calls.append((table, filters))
        if isinstance(self.rows, Exception):
            raise self.rows
        return self.rows

    def close(self) -> None:
        self.closed = True


def row(
    state: str, ended_at: datetime | None, identity: str = "a" * 40
) -> dict[str, object]:
    return {
        "lane_id": "shared",
        "identity_hash": identity,
        "attempt": 1,
        "state": state,
        "reason": None,
        "ended_at": ended_at,
    }


def tick() -> ModelRuntimeTick:
    return ModelRuntimeTick(
        tick_id=uuid4(),
        now=NOW,
        scheduled_at=NOW,
        sequence_number=1,
        correlation_id=uuid4(),
        scheduler_id="test",
        tick_interval_ms=1000,
    )


def test_the_table_is_a_contract_field() -> None:
    assert load_schedule().receipts_table == "lane_mirror_receipts"


def test_rows_become_receipts_and_the_reader_is_closed() -> None:
    q = FakeQuery([row("GATED_OK", NOW - timedelta(minutes=5))])
    receipts = ProjectionLaneReceiptReader(lambda: q, "lane_mirror_receipts")("shared")
    assert receipts[0].state is EnumReceiptState.GATED_OK
    assert receipts[0].reason == ""
    assert q.calls == [("lane_mirror_receipts", {"lane_id": "shared"})]
    assert q.closed


@pytest.mark.parametrize(
    "rows",
    [RuntimeError("down"), [{"lane_id": "shared"}], [row("BOGUS", NOW)]],
)
def test_a_failed_or_malformed_read_raises_and_is_never_an_empty_answer(
    rows: list[dict[str, object]] | Exception,
) -> None:
    q = FakeQuery(rows)
    with pytest.raises(LaneReceiptReadError, match=r"^lane-receipts-read-"):
        ProjectionLaneReceiptReader(lambda: q, "t")("shared")
    assert q.closed


def test_an_unopenable_reader_raises_typed() -> None:
    def boom() -> FakeQuery:
        raise OSError("no dsn")

    with pytest.raises(LaneReceiptReadError, match="unopenable"):
        ProjectionLaneReceiptReader(boom, "t")("shared")


def test_the_live_tick_fires_once_late_through_the_projection_reader() -> None:
    q = FakeQuery([row("GATED_OK", NOW - timedelta(days=1))])
    handler = HandlerLaneRefreshTick(
        read_receipts=ProjectionLaneReceiptReader(lambda: q, "lane_mirror_receipts")
    )
    command = handler.handle(tick())
    assert command is not None
    assert command.lane_id == "shared"


def test_an_induced_stale_mirror_alarms_on_the_ground_state_line() -> None:
    q = FakeQuery([row("GATED_OK", NOW - timedelta(hours=30))])
    receipts = ProjectionLaneReceiptReader(lambda: q, "lane_mirror_receipts")("shared")
    line = HandlerLaneGroundStateLine().handle(
        ModelLaneGroundStateRequest(
            lane_id="shared",
            receipts=receipts,
            fresh_identity_hash="a" * 40,
            now=NOW,
        )
    )
    assert line.alarms == ("stale",)
