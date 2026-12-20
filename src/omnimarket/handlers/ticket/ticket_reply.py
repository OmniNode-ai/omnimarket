# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Validate a ticket effect's typed completion before consuming its result."""

from __future__ import annotations

import json
from functools import cache

from pydantic import ValidationError

from omnimarket.handlers.ticket.ticket_cli import load_ticket_topics
from omnimarket.models.model_ticket_io import (
    EnumTicketOperation,
    ModelCreateTicketResult,
)
from omnimarket.models.scm import ModelScmTerminal
from omnimarket.models.ticket_write_io import (
    ModelTicketWriteCompleted,
    ModelTicketWriteRequest,
)

_ticket_topics = cache(load_ticket_topics)


def _matches_operation(
    request: ModelTicketWriteRequest, reply: ModelTicketWriteCompleted
) -> bool:
    """Require observed results for the operations used by both closers."""
    result = reply.result
    if request.operation == EnumTicketOperation.LIST_OPEN:
        return (
            not reply.replayed
            and not result.ticket_id
            and result.status == "listed"
            and "candidate_ids" in result.model_fields_set
        )
    if not request.ticket_id or result.ticket_id != request.ticket_id:
        return False
    match request.operation:
        case EnumTicketOperation.READ:
            return (
                not reply.replayed
                and result.status == "read"
                and bool(result.ticket_status.strip())
                and {"description_body", "assignee"} <= result.model_fields_set
            )
        case EnumTicketOperation.COMMENT:
            return result.status == "commented" and bool(result.comment_id.strip())
        case EnumTicketOperation.TRANSITION:
            return (
                result.status == "transitioned"
                and result.ticket_status == request.state
            )
        case _:
            return False


def completed_result(
    request: ModelTicketWriteRequest, terminal: ModelScmTerminal
) -> ModelCreateTicketResult | None:
    """Require the command identity in the reply itself, even on the success topic."""
    topics = _ticket_topics()
    receipt = terminal.receipt
    if (
        terminal.failed
        or receipt.correlation_id != request.correlation_id
        or receipt.command_topic != topics.command
        or receipt.terminal_topic != topics.success
        or request.dry_run
    ):
        return None
    try:
        reply = ModelTicketWriteCompleted.model_validate_json(
            json.dumps(terminal.payload), strict=True
        )
    except ValidationError:
        return None
    if (
        not {"outcome", "replayed"} <= reply.model_fields_set
        or reply.correlation_id != request.correlation_id
        or reply.idempotency_key != request.idempotency_key
        or reply.requested_by_lane != request.requested_by_lane
        or reply.requested_by_run != request.requested_by_run
        or reply.operation != request.operation
    ):
        return None

    result = reply.result
    if (
        not {"ok", "dry_run"} <= result.model_fields_set
        or result.operation != request.operation
        or not result.ok
        or result.refusal
        or result.dry_run
    ):
        return None
    return result if _matches_operation(request, reply) else None
