# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Command-line handling of the queue backfill entry, including ``--tracker`` (OMN-27478).

``<queue-file> [--tracker <tracker-file>] < facts.json``. The tracker table is read into one
row per work row; each row's ticket joins the optional ``tickets`` list of the stdin facts.
The caller passes the append handler in, so this module builds no handler.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import TextIO

from omnimarket.models.queue_backfill import (
    ModelQueueBackfillRequest,
    ModelTicketFact,
    ModelTrackerRow,
)
from omnimarket.nodes.node_active_work_binding_compute.handlers.handler_active_work_binding import (
    parse_tracker_rows,
)
from omnimarket.nodes.node_queue_backfill_compute.handlers.handler_queue_backfill import (
    TRACKER_LABELS,
    waiting_no_live_owner,
)
from omnimarket.nodes.node_queue_backfill_effect.handlers.handler_queue_backfill_append import (
    HandlerQueueBackfillAppend,
)
from omnimarket.nodes.node_queue_backfill_effect.models.model_queue_backfill_append import (
    ModelQueueBackfillAppendRequest,
)

USAGE = (
    "usage: python -m omnimarket.nodes.node_queue_backfill_effect <queue-file> "
    "[--tracker <tracker-file>] < facts.json\n"
)
_TICKET = re.compile(r"OMN-\d+")
_PR_REF = re.compile(r"[\w.-]+#\d+(?:\s+(\w+))?")
_TERMINAL_WORDS = frozenset({"merged", "closed"})
_MAC_ONLY = re.compile(r"MAC-ONLY", re.IGNORECASE)


def _label(state: str) -> str:
    words = state.split()
    return words[0].upper() if words else ""


def tracker_model_rows(
    text: str, facts: dict[str, ModelTicketFact]
) -> list[ModelTrackerRow]:
    """One typed row per tracker row; a ticket with no fact joins as a bare fact."""
    out: list[ModelTrackerRow] = []
    for row in parse_tracker_rows(text):
        found = _TICKET.search(row.tickets)
        ticket_id = found.group(0) if found else ""
        refs = [m.group(1) or "" for m in _PR_REF.finditer(row.pr)]
        terminal = [w.lower() in _TERMINAL_WORDS for w in refs]
        out.append(
            ModelTrackerRow(
                row_id=row.row_id,
                label=_label(row.state),
                ticket=facts.get(ticket_id) or ModelTicketFact(id=ticket_id),
                has_open_pr=bool(refs) and not all(terminal),
                prs_terminal=bool(refs) and all(terminal),
                mac_only=bool(_MAC_ONLY.search(row.state)),
                area=row.tickets,
                next_step=row.next_step,
                owner_readings=[row.owner] if row.owner else [],
            )
        )
    return out


def _skip_line(row_id: str, ticket: str, reason: str) -> str:
    return f"SKIPPED {row_id or '-'} {ticket or '-'} {reason}"


def run(
    argv: list[str],
    stdin: TextIO,
    stdout: TextIO,
    stderr: TextIO,
    handler: HandlerQueueBackfillAppend,
) -> int:
    args = argv[1:]
    tracker: str | None = None
    if len(args) == 3 and args[1] == "--tracker":
        tracker = args[2]
    elif len(args) != 1:
        stderr.write(USAGE)
        return 2
    facts = ModelQueueBackfillRequest.model_validate_json(stdin.read())
    printed_skips: list[str] = []
    if tracker is not None:
        by_id = {t.id: t for t in facts.tickets}
        rows: list[ModelTrackerRow] = []
        for row in tracker_model_rows(Path(tracker).read_text(), by_id):
            prior = [
                r.owner_readings
                for r in facts.tracker_rows
                if r.row_id == row.row_id and r.owner_readings
            ]
            if prior:
                row = row.model_copy(
                    update={"owner_readings": [*prior[-1], *row.owner_readings]}
                )
            if row.label not in TRACKER_LABELS and not waiting_no_live_owner(row):
                printed_skips.append(
                    _skip_line(row.row_id, row.ticket.id, f"label-{row.label.lower()}")
                )
            elif row.ticket.id not in by_id:
                printed_skips.append(
                    _skip_line(row.row_id, row.ticket.id, "ticket-facts-absent")
                )
            else:
                rows.append(row)
        facts = facts.model_copy(update={"tracker_rows": [*facts.tracker_rows, *rows]})
    result = handler.handle(
        ModelQueueBackfillAppendRequest(queue_path=args[0], facts=facts)
    )
    for line in result.printed:
        stdout.write(line + "\n")
    for s in [*result.skipped]:
        printed_skips.append(_skip_line(s.row_id, s.ticket, s.reason))
    for line in printed_skips:
        stdout.write(line + "\n")
    return 0
