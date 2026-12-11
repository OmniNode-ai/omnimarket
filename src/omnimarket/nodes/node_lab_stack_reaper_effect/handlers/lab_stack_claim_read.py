# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Per-lane claim reads for the lab stack reaper.

A pass judges a handful of stack lanes, and the whole 14-day claim window is orders of
magnitude larger than the rows those lanes own. This reads the window's CLAIM and TERMINAL
rows of only the judged lanes (and of the lanes that claimed a judged ticket), file by file,
through the shared claim window reader, so the store's refusal when a named roll is
unreadable is the same one.
"""

from __future__ import annotations

from collections.abc import Callable, Collection
from datetime import datetime
from pathlib import Path

from omnimarket.handlers.claim_index import Source, window_sources

from .lab_stack_support import cell_value, cells_of, tickets_of

WINDOW_HOURS = 336
KINDS = frozenset({"CLAIM", "TERMINAL"})


def _lane_filter(lanes: frozenset[str]) -> Callable[[str], bool]:
    def keep(line: str) -> bool:
        cells = cells_of(line)
        return (
            len(cells) >= 3
            and cells[1].upper() in KINDS
            and cell_value(cells, "lane").lower() in lanes
        )

    return keep


def _ticket_filter(tickets: frozenset[str]) -> Callable[[str], bool]:
    def keep(line: str) -> bool:
        cells = cells_of(line)
        return (
            len(cells) >= 3
            and cells[1].upper() == "CLAIM"
            and bool(
                tickets_of(
                    cell_value(cells, "ticket") + " " + cell_value(cells, "tickets")
                )
                & tickets
            )
        )

    return keep


def lane_window_sources(
    ledger: Path,
    ledger_name: str,
    *,
    now: datetime,
    lanes: Collection[str],
    tickets: Collection[str] = (),
    hours: int = WINDOW_HOURS,
) -> list[Source]:
    """The window's sources holding only the rows of `lanes` and of ticket claimants."""
    path = ledger
    judged = frozenset(lane.lower() for lane in lanes if lane)
    wanted = frozenset(tickets)
    if wanted:
        for source in window_sources(
            path, ledger_name, now=now, hours=hours, line_filter=_ticket_filter(wanted)
        ):
            for line in source.text.splitlines():
                cells = cells_of(line)
                if len(cells) >= 3:
                    judged |= {cell_value(cells, "lane").lower()} - {""}
    return window_sources(
        path, ledger_name, now=now, hours=hours, line_filter=_lane_filter(judged)
    )
