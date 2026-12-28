# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""CLAIM and TERMINAL rows for the lab stack reaper, from the bus-backed work-ledger reader.

No ledger file is opened (OMN-26525). A pass reads the claims of one stack lane at a time, never the
whole claim window (OMN-27372): a short control read, then the claims naming a judged ticket, then the
window's rows of each judged lane and of each lane those claims name.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Sequence
from datetime import UTC, datetime, timedelta
from importlib.resources import files

import yaml

from omnimarket.handlers.ledger_rows_via_node import read_ledger_rows_range_via_node

from .lab_stack_support import cell_value, cells_of, tickets_of

#: The reader name the deployed overlay lists in ``moved_readers``.
LEDGER_READER = "lab-stack-reaper"
WINDOW_HOURS = 336
_BOUNDS = yaml.safe_load(
    (
        files("omnimarket.nodes.node_lab_stack_reaper_effect") / "contract.yaml"
    ).read_text(encoding="utf-8")
)["claim_read_bounds"]
#: The positive control's window, declared in the node contract.
CONTROL_HOURS: int = _BOUNDS["control_hours"]
KINDS = ("CLAIM", "TERMINAL")
#: A lane name the reader accepts; a container label of any other shape names no ledger lane.
_LANE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:@/+-]{0,127}")


#: ``(hours, kinds, lanes, terms)`` to the matching rows of the last ``hours`` hours.
ClaimRowsSource = Callable[
    [int, Sequence[str], Sequence[str], Sequence[str]], Sequence[str]
]


def claim_rows_over_bus(
    hours: int,
    kinds: Sequence[str],
    lanes: Sequence[str],
    terms: Sequence[str],
) -> Sequence[str]:
    """One run of the rows loader node: a range read, narrowed by lane or by term.

    The loader reads each named lane and term on its own. With no file fallback named, a stale or
    unread answer is ``LedgerRowsUnreadableError``.
    """
    return read_ledger_rows_range_via_node(
        LEDGER_READER,
        datetime.now(UTC) - timedelta(hours=hours),
        kinds=tuple(kinds),
        lanes=tuple(lanes),
        terms=tuple(terms),
    )


def _claim_cells(rows: Sequence[str]) -> list[list[str]]:
    return [
        cells
        for cells in map(cells_of, rows)
        if len(cells) >= 3 and cells[1].upper() == "CLAIM"
    ]


def _names_ticket(cells: list[str], wanted: set[str]) -> bool:
    named = cell_value(cells, "ticket") + " " + cell_value(cells, "tickets")
    return bool(tickets_of(named) & wanted)


def read_claim_rows(
    source: ClaimRowsSource,
    lanes: Collection[str] = (),
    tickets: Collection[str] = (),
) -> Sequence[str]:
    """The rows of the judged lanes and of the lanes that claimed a judged ticket.

    Raises ``LedgerRowsUnreadableError`` when unread, and ``ValueError`` when the control read holds
    no CLAIM row: a pass removes containers that no claim owns, so an empty answer is never taken as
    proof.
    """
    if not _claim_cells(source(CONTROL_HOURS, ("CLAIM",), (), ())):
        raise ValueError("work-ledger reader answered no CLAIM row (positive control)")
    judged = set(lanes)
    wanted = set(tickets)
    if wanted:
        named = source(WINDOW_HOURS, ("CLAIM",), (), tuple(sorted(wanted)))
        judged |= {
            cell_value(cells, "lane")
            for cells in _claim_cells(named)
            if _names_ticket(cells, wanted)
        }
    readable = tuple(sorted(lane for lane in judged if _LANE_RE.fullmatch(lane)))
    if not readable:
        return ()
    return source(WINDOW_HOURS, KINDS, readable, ())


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
            and _names_ticket(cells, wanted)
        ):
            judged |= {cell_value(cells, "lane").lower()} - {""}
    return [
        line
        for line, cells in parsed
        if len(cells) >= 3
        and cells[1].upper() in KINDS
        and cell_value(cells, "lane").lower() in judged
    ]
