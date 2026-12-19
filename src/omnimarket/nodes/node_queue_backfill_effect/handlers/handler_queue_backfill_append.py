# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Append the derived queue lines to the session queue file.

A queue file that already holds lines still takes the append. A ticket already named in
the file is passed to the compute as queued, so a second call never repeats a line. The printed lines are what the fill prints in place of
QUEUE-EMPTY.
"""

from __future__ import annotations

import re
from pathlib import Path

from omnimarket.nodes.node_queue_backfill_compute.handlers.handler_queue_backfill import (
    HandlerQueueBackfill,
)
from omnimarket.nodes.node_queue_backfill_effect.models.model_queue_backfill_append import (
    ModelQueueBackfillAppendRequest,
    ModelQueueBackfillAppendResult,
)

_TICKET = re.compile(r"OMN-\d+")


class HandlerQueueBackfillAppend:
    def handle(
        self, request: ModelQueueBackfillAppendRequest
    ) -> ModelQueueBackfillAppendResult:
        path = Path(request.queue_path)
        existing = path.read_text() if path.exists() else ""
        queued = sorted(set(_TICKET.findall(existing)))
        facts = request.facts.model_copy(
            update={"queued_tickets": sorted({*request.facts.queued_tickets, *queued})}
        )
        result = HandlerQueueBackfill().handle(facts)
        body = "".join(f"{line.tsv}\n" for line in result.lines)
        if body:
            with path.open("a") as fh:
                if existing and not existing.endswith("\n"):
                    fh.write("\n")
                fh.write(body)
        printed = (
            [line.tsv for line in result.lines]
            + result.printed_lines
            + result.unread_lines
        )
        if result.queue_empty_line:
            printed.append(result.queue_empty_line)
        return ModelQueueBackfillAppendResult(
            appended=len(result.lines), printed=printed, skipped=result.skipped
        )
