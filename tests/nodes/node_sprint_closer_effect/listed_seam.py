# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A ticket list holding the given tickets, each one the closer's choice takes, wired as the closer wires it."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from omnimarket.models.model_linear_snapshot import (
    ModelLinearSnapshot,
    ModelSnapshotAttachment,
    ModelSnapshotIssue,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.handler_sprint_closer_ticket_choice import (
    HandlerSprintCloserTicketChoice,
)
from omnimarket.nodes.node_sprint_closer_effect.models.model_sprint_closer import (
    ModelTicketListRead,
    ModelTicketListReadRequest,
)


class ListedRead:
    """The list-read handler's answer for a list that was read well."""

    def __init__(self, ticket_ids: Sequence[str]) -> None:
        merged = ModelSnapshotAttachment(
            sourceType="github", metadata={"status": "merged"}
        )
        self.snapshot = ModelLinearSnapshot(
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

    def handle(self, request: ModelTicketListReadRequest) -> ModelTicketListRead:
        return ModelTicketListRead(
            snapshot=self.snapshot, written_at="2026-12-25T00:00:00Z"
        )


def listed(ticket_ids: Sequence[str]) -> dict[str, Any]:
    """The closer's three list fields for these tickets."""
    return {
        "ticket_list_dir": "unused",
        "ticket_list": ListedRead(ticket_ids),
        "ticket_choice": HandlerSprintCloserTicketChoice(),
    }
