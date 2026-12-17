# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""not_before gating on the floor-fill work queue: lease blocked until the gate lifts."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_floor_fill_orchestrator.handlers.handler_floor_fill_work_queue import (
    HandlerFloorFillWorkQueue,
    NotBeforeError,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.store import (
    InMemoryFloorStateStore,
)

pytestmark = pytest.mark.unit

T0 = datetime(2026, 12, 14, 18, 0, tzinfo=UTC)


class _Clock:
    def __init__(self) -> None:
        self.now = T0

    def __call__(self) -> datetime:
        return self.now


def _queue() -> tuple[HandlerFloorFillWorkQueue, _Clock]:
    clock = _Clock()
    return (
        HandlerFloorFillWorkQueue(
            store=InMemoryFloorStateStore(), now=clock, lease_ttl_seconds=600
        ),
        clock,
    )


def _row(queue: HandlerFloorFillWorkQueue, key: str) -> dict[str, Any]:
    row = queue.row(key)
    assert row is not None
    return row


def test_floor_fill_not_before_gates_lease() -> None:
    queue, clock = _queue()
    gate = T0 + timedelta(seconds=300)
    queue.enqueue_documents({"lane-a": "brief"}, not_before=gate)

    # Row is created in released state with the not_before timestamp.
    row = _row(queue, "lane-a")
    assert row["state"] == "released"
    assert row["not_before"] == gate.isoformat()

    # Lease is refused before the gate time.
    assert queue.lease("lane-a", "placer-1") is False

    # Advance clock to exactly the gate time — lease succeeds.
    clock.now = gate
    assert queue.lease("lane-a", "placer-1") is True


def test_floor_fill_not_before_never_earlier() -> None:
    queue, _ = _queue()
    late = T0 + timedelta(seconds=600)
    early = T0 + timedelta(seconds=120)

    # First enqueue with a late gate.
    queue.enqueue_documents({"lane-a": "brief"}, not_before=late)
    assert _row(queue, "lane-a")["not_before"] == late.isoformat()

    # Re-import with an earlier not_before must NOT lower the stored value.
    queue.enqueue_documents({"lane-a": "brief"}, not_before=early)
    assert _row(queue, "lane-a")["not_before"] == late.isoformat()

    # Re-import with a later not_before raises the stored value.
    even_later = T0 + timedelta(seconds=900)
    queue.enqueue_documents({"lane-a": "brief"}, not_before=even_later)
    assert _row(queue, "lane-a")["not_before"] == even_later.isoformat()


def test_floor_fill_not_before_requires_utc() -> None:
    queue, _ = _queue()

    # A naive datetime (no tzinfo) must be rejected.
    naive = T0.replace(tzinfo=None)
    with pytest.raises(NotBeforeError):
        queue.enqueue_documents({"lane-a": "brief"}, not_before=naive)

    # An aware time in another offset is accepted and stored as UTC.
    offset_dt = datetime(2026, 12, 14, 23, 0, tzinfo=timezone(timedelta(hours=5)))
    queue.enqueue_documents({"lane-a": "brief"}, not_before=offset_dt)
    assert _row(queue, "lane-a")["not_before"] == T0.isoformat()


def test_floor_fill_not_before_contract_names_the_input() -> None:
    contract = Path(__file__).resolve().parents[1] / "contract.yaml"
    assert "not_before" in contract.read_text(encoding="utf-8")
