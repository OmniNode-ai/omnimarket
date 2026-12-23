# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""CLAIM and TERMINAL rows for the lab stack reaper, from the bus-backed work-ledger reader.

No ledger file is opened (OMN-26525). One read per pass answers the claim window; the judgement
then folds only the rows of the judged lanes, and of the lanes that claimed a judged ticket.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Sequence
from datetime import UTC, datetime, timedelta

from omnimarket.handlers.ledger_rows_via_node import read_ledger_rows_range_via_node

from .lab_stack_support import cell_value, cells_of, tickets_of

#: The reader name the deployed overlay lists in ``moved_readers``.
LEDGER_READER = "lab-stack-reaper"
WINDOW_HOURS = 336
KINDS = ("CLAIM", "TERMINAL")


ClaimRowsSource = Callable[[], Sequence[str]]


def claim_rows_over_bus() -> Sequence[str]:
    """The window's CLAIM and TERMINAL rows from the rows loader node.

    A range read: it narrows by row type and prints the whole answer. A full claim window is
    larger than the reader node's stdout bound. With no file fallback named, a stale or unread
    answer is ``LedgerRowsUnreadableError``.
    """
    return read_ledger_rows_range_via_node(
        LEDGER_READER,
        datetime.now(UTC) - timedelta(hours=WINDOW_HOURS),
        kinds=KINDS,
    )


def read_claim_rows(source: ClaimRowsSource) -> Sequence[str]:
    """The rows of ``source``, held to a positive control.

    Raises ``LedgerRowsUnreadableError`` when unread, and ``ValueError`` on an answer with no CLAIM row: a
    pass removes containers that no claim owns, so an empty window is never taken as proof.
    """
    rows = source()
    if not any(cells_of(line)[1:2] == ["CLAIM"] for line in rows):
        raise ValueError("work-ledger reader answered no CLAIM row (positive control)")
    return rows


def lane_claim_rows(
    rows: Sequence[str], lanes: Collection[str], tickets: Collection[str] = ()
) -> list[str]:
    """The CLAIM and TERMINAL rows of ``lanes`` and of the lanes that claimed a ticket."""
    parsed = [(line, cells_of(line)) for line in rows]
    judged = {lane.lower() for lane in lanes if lane}
    wanted = set(tickets)
    for _, cells in parsed:
        if (
            len(cells) >= 3
            and cells[1].upper() == "CLAIM"
            and tickets_of(
                cell_value(cells, "ticket") + " " + cell_value(cells, "tickets")
            )
            & wanted
        ):
            judged |= {cell_value(cells, "lane").lower()} - {""}
    return [
        line
        for line, cells in parsed
        if len(cells) >= 3
        and cells[1].upper() in KINDS
        and cell_value(cells, "lane").lower() in judged
    ]
