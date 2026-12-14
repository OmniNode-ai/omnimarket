# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The queue backfill effect appends at least ten valid lines to an emptied queue (OMN-27478)."""

from __future__ import annotations

from pathlib import Path

import pytest

from omnimarket.nodes.node_queue_backfill_compute.models.model_queue_backfill import (
    ModelQueueBackfillRequest,
)
from omnimarket.nodes.node_queue_backfill_effect.handlers.handler_queue_backfill_append import (
    HandlerQueueBackfillAppend,
)
from omnimarket.nodes.node_queue_backfill_effect.models.model_queue_backfill_append import (
    ModelQueueBackfillAppendRequest,
)

pytestmark = pytest.mark.unit


def facts() -> ModelQueueBackfillRequest:
    return ModelQueueBackfillRequest.model_validate(
        {
            "sprint_tickets": [
                {"id": f"OMN-{i}", "title": f"t{i}"} for i in range(1, 13)
            ],
            "live_claim_tickets": ["OMN-12"],
        }
    )


def test_emptied_queue_file_gets_at_least_ten_valid_lines(tmp_path: Path) -> None:
    q = tmp_path / "goal-backlog.tsv"
    q.write_text("")
    result = HandlerQueueBackfillAppend().handle(
        ModelQueueBackfillAppendRequest(queue_path=str(q), facts=facts())
    )
    rows = [r for r in q.read_text().splitlines() if r]
    assert result.appended == len(rows) == 11
    assert all(len(r.split("\t")) == 4 for r in rows)
    assert result.printed == rows


def test_non_empty_queue_is_left_alone(tmp_path: Path) -> None:
    q = tmp_path / "goal-backlog.tsv"
    q.write_text("lane\tsprint\tOMN-99\tx\n")
    result = HandlerQueueBackfillAppend().handle(
        ModelQueueBackfillAppendRequest(queue_path=str(q), facts=facts())
    )
    assert result.appended == 0
    assert q.read_text() == "lane\tsprint\tOMN-99\tx\n"


def test_unread_feed_prints_typed_line_not_queue_empty(tmp_path: Path) -> None:
    q = tmp_path / "goal-backlog.tsv"
    f = ModelQueueBackfillRequest.model_validate(
        {"unread_sources": [{"source": "ticket-feed", "reason": "snapshot failed"}]}
    )
    result = HandlerQueueBackfillAppend().handle(
        ModelQueueBackfillAppendRequest(queue_path=str(q), facts=f)
    )
    assert result.printed == ["TICKET-FEED-UNREAD reason=snapshot failed"]
    assert not q.exists()
