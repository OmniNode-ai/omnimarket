# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A ticket list holding the given tickets, each one the closer's choice takes."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import UTC, datetime

from omnimarket.nodes.node_linear_snapshot_effect.models.model_linear_snapshot import (
    ModelLinearSnapshot,
    ModelSnapshotAttachment,
    ModelSnapshotIssue,
)


def listed(
    ticket_ids: Sequence[str],
) -> Callable[[], tuple[ModelLinearSnapshot, datetime]]:
    merged = ModelSnapshotAttachment(sourceType="github", metadata={"status": "merged"})
    snapshot = ModelLinearSnapshot(
        operator="me-id",
        issues=tuple(
            ModelSnapshotIssue(
                id=ticket_id,
                title=ticket_id,
                status="Backlog",
                statusType="backlog",
                assignee="me-id",
                updatedAt="2026-12-25T00:00:00Z",
                description="- [ ] AC1: one -- falsifier: uv run pytest tests/test_one.py\n",
                attachments=(merged,),
                children=(),
            )
            for ticket_id in ticket_ids
        ),
    )
    return lambda: (snapshot, datetime(2026, 12, 25, tzinfo=UTC))
