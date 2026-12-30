# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A line refused as ended-* stays refused until its base brief is edited; other refusals keep the resend rule."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from omnimarket.nodes.node_floor_fill_orchestrator.handlers.handler_floor_fill_work_queue import (
    HandlerFloorFillWorkQueue,
)
from omnimarket.nodes.node_floor_fill_orchestrator.tests.support_sqlite_store import (
    SqliteFloorStateStore,
)

pytestmark = pytest.mark.unit

T0 = datetime(2026, 12, 14, 18, 0, tzinfo=UTC)


def _queue(tmp_path: Path, now: datetime = T0) -> HandlerFloorFillWorkQueue:
    store = SqliteFloorStateStore(str(tmp_path / "shared.db"), busy_timeout_seconds=5)
    return HandlerFloorFillWorkQueue(
        store=store, now=lambda: now, lease_ttl_seconds=600
    )


def _ended(
    tmp_path: Path, reason: str, base: str = "brief"
) -> HandlerFloorFillWorkQueue:
    """Line refused with ``reason`` after the queue appended its end paragraph to the stored brief."""
    q = _queue(tmp_path)
    q.enqueue_documents({"alpha:a1": base})
    assert q.lease("alpha:a1", "host-a")
    q.put_document(
        "alpha:a1", base + "\n\nPrevious end of this lane: outcome: partial\nContinue"
    )
    assert q.refuse("alpha:a1", "host-a", reason)
    return q


def _refused_at_four(tmp_path: Path) -> None:
    queue = _queue(tmp_path)
    queue.enqueue_documents({"alpha:a1": "doc-v1"})
    assert queue.lease("alpha:a1", "host-a")
    assert queue.complete("alpha:a1", "host-a")
    assert queue.reopen("alpha:a1", "lane never started")
    for hour in range(1, 5):
        later = _queue(tmp_path, T0 + timedelta(hours=hour))
        assert later.lease("alpha:a1", "host-a")
        assert later.release("alpha:a1", "host-a", "NOT-PLACED")
    last = _queue(tmp_path, T0 + timedelta(hours=5))
    assert last.lease("alpha:a1", "host-a")
    assert last.refuse("alpha:a1", "host-a", "attempts=4: NOT-PLACED")


@pytest.mark.parametrize(
    "reason", ["ended-partial after 2 sends", "ended-needs-pr-open after 1 sends"]
)
def test_activate_keeps_ended_line_refused(tmp_path: Path, reason: str) -> None:
    q = _ended(tmp_path, reason)
    q.enqueue_documents({"alpha:a1": "brief"})
    q.put_document("alpha:a1", "brief")
    assert q.activate(["alpha:a1"]) == 0
    row = q.row("alpha:a1") or {}
    assert row["state"] == "refused"
    assert row["reason"] == reason


def test_activate_releases_edited_ended_line(tmp_path: Path) -> None:
    q = _ended(tmp_path, "ended-partial after 2 sends")
    q.put_document("alpha:a1", "brief edited")
    assert q.activate(["alpha:a1"]) == 1
    row = q.row("alpha:a1") or {}
    assert row["state"] == "released"
    assert row.get("attempts", 0) == 0
    assert row.get("restarts", 0) == 0


def test_activate_resend_keeps_restarts(tmp_path: Path) -> None:
    _refused_at_four(tmp_path)
    q = _queue(tmp_path, T0 + timedelta(hours=6))
    q.put_document("alpha:a1", "doc-v1")
    assert q.activate(["alpha:a1"]) == 1
    row = q.row("alpha:a1") or {}
    assert row["state"] == "released"
    assert (row["attempts"], row["restarts"]) == (4, 1)
