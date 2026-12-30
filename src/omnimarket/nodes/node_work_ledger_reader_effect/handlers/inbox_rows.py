# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The open entries of an inbox point answer, printed as the ledger rows an inbox fold reads (OMN-17427).

The ledger-msg inbox reader folds MSG, ACK, HOLD and RELEASE rows: every MSG addressed to the lane (or ``all``) with
no ACK and every HOLD with no RELEASE. The store's inbox point verb answers that open set from the state table, one
line per entry with its stamp (``at=``), sender, id and receipt cell; an entry to ``all`` is marked ``FYI``. Each
line becomes one row with the cells the fold and its readers take, addressed to the lane or to ``all``. Lines with
no stamp cell come from a query node that predates it, and are not converted: the caller reads the rows instead.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

_ENTRY = re.compile(
    r"^  (?P<fyi>FYI )?(?P<type>MSG|HOLD) id=(?P<id>\S+) from=(?P<sender>\S+)"
    r"(?: at=(?P<at>\S+))?(?: receipt=(?P<receipt>\S+))? db:\S+: (?P<text>.*)$"
)


def inbox_lines_as_rows(lines: Sequence[str], lane: str) -> tuple[str, ...] | None:
    """One ledger row per open entry line, in answer order; None when an entry line has no stamp cell.

    The summary line, the stale heading and the limit line are not entries and print nothing.
    """
    rows: list[str] = []
    for line in lines:
        entry = _ENTRY.match(line)
        if entry is None:
            continue
        if entry["at"] is None:
            return None
        cells = [
            entry["at"],
            entry["type"],
            f"from={entry['sender']}",
            f"to={'all' if entry['fyi'] else lane}",
            f"id={entry['id']}",
        ]
        if entry["receipt"]:
            cells.append(f"receipt={entry['receipt']}")
        rows.append(" | ".join([*cells, entry["text"]]))
    return tuple(rows)


__all__ = ["inbox_lines_as_rows"]
