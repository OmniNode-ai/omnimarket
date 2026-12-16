# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which ledger rows carry ``via=bus`` (OMN-20544 AC2). Pure: it reads no file and no database.

AC2 of the ticket: over one UTC day every row except RULING and OPERATOR-CONSENT carries
``via=bus``. A row is a bus row when the *last* ``via=`` cell of its first line names the bus
(``via=bus`` or ``via=bus:<host>``). A relay hop writes ``via=relay:<host>`` and the bus stamps its
own ``via=bus:<host>`` after it on accept, so the last cell is the writer's. Only the pipe-delimited
cells after the type are read: the words of the row are free text and never count.
"""

from __future__ import annotations

import re
from datetime import datetime

from omnimarket.handlers.work_ledger_fold import parse_stamp

__all__ = ["EXEMPT_KINDS", "bus_via_counts", "carries_bus_via", "is_exempt_kind"]

# The two row kinds that stay local until their own writer moves (OMN-20282) and carry no ``via=``.
EXEMPT_KINDS = frozenset({"RULING", "OPERATOR-CONSENT"})
_VIA = re.compile(r"^via=(\S+)$")


def _cells(raw: str) -> list[str]:
    return [cell.strip() for cell in raw.split("\n", 1)[0].split(" | ")]


def is_exempt_kind(raw: str) -> bool:
    """True for a RULING or OPERATOR-CONSENT row."""
    cells = _cells(raw)
    return len(cells) > 1 and cells[1] in EXEMPT_KINDS


def carries_bus_via(raw: str) -> bool:
    """True when the last ``via=`` cell of the row (after the timestamp and type) names the bus."""
    vias = [m.group(1) for cell in _cells(raw)[2:] if (m := _VIA.match(cell))]
    return bool(vias) and vias[-1].split(":", 1)[0] == "bus"


def bus_via_counts(
    file_rows: list[str], since: datetime, until: datetime
) -> dict[str, int]:
    """The two report counts for the rows stamped inside the window ``since..until``."""
    window = [
        raw
        for raw in file_rows
        if since <= parse_stamp(raw.split(" | ", 1)[0]) <= until
    ]
    exempt = [raw for raw in window if is_exempt_kind(raw)]
    return {
        "rows_without_bus_via": sum(
            not carries_bus_via(raw) for raw in window if raw not in exempt
        ),
        "exempt_rows_without_bus_via": sum(not carries_bus_via(raw) for raw in exempt),
    }
