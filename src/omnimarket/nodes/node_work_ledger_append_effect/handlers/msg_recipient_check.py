# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A message no recipient can read (OMN-21090).

A lane has ended when a TERMINAL follows its newest CLAIM; a TERMINAL that names an earlier CLAIM of the lane
closes that one only. A MSG with no ``re=`` whose every ``to=`` lane has ended is refused. A lane with no CLAIM
is not ended, and a reply is never judged. A read that fails refuses nothing and says the check did not run.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from omnimarket.handlers import ledger_row_grammar as grammar
from omnimarket.nodes.node_work_ledger_append_effect.protocols.bus_ledger_store import (
    LedgerStoreRecordError,
)

logger = logging.getLogger(__name__)

LANE_ROW_TYPES = ("CLAIM", "TERMINAL")


@dataclass(frozen=True)
class RecipientReading:
    """The refusal of the request, or None; ``note`` is what an accepted answer adds."""

    refusal: str | None = None
    note: str = ""


def _recipients(rows: str) -> list[tuple[str, ...]]:
    """The ``to=`` lanes of each MSG row of the request that is not a reply."""
    found: list[tuple[str, ...]] = []
    for line in rows.splitlines():
        row = grammar.parse_row(line, types=frozenset({"MSG"}))
        if row is None or row.token("re") is not None:
            continue
        named = tuple(
            dict.fromkeys(lane for lane in (row.token("to") or "").split(",") if lane)
        )
        if named:
            found.append(named)
    return found


def _ended(lane: str, rows: Sequence[grammar.Row]) -> str | None:
    """``<lane> ended <stamp> parent=<lane>`` when the lane's newest CLAIM has a TERMINAL, else None."""
    claim: grammar.Row | None = None
    end: grammar.Row | None = None
    claimed: set[str] = set()
    for row in sorted(rows, key=lambda item: item.stamp):
        if row.token("lane") != lane:
            continue
        if row.row_type == "CLAIM":
            claim, end = row, None
            claimed.add(row.stamp)
        elif claim is not None and end is None:
            named = row.value("closes-claim") or row.value("closes")
            if named == claim.stamp or named not in claimed:
                end = row
    if not (claim and end):
        return None
    return f"{lane} ended {end.stamp} parent={claim.token('parent') or end.token('parent') or 'none'}"


def check_recipients(
    rows: str, read_lane_rows: Callable[[Sequence[str]], str]
) -> RecipientReading:
    """Judge the request's MSG rows against the CLAIM and TERMINAL rows of the lanes they name.

    The ledger is read only when the request holds a MSG that is not a reply."""
    messages = _recipients(rows)
    if not messages:
        return RecipientReading()
    lanes = tuple(dict.fromkeys(lane for named in messages for lane in named))
    try:
        history = [
            row
            for line in read_lane_rows(lanes).splitlines()
            if (row := grammar.parse_row(line, types=frozenset(LANE_ROW_TYPES)))
        ]
    except Exception as exc:  # a read that fails must never stop a message
        logger.warning("work-ledger recipient check did not run: %s", exc)
        cause = exc.__cause__ if isinstance(exc, LedgerStoreRecordError) else exc
        return RecipientReading(
            note=f"recipient check did not run ({type(cause).__name__})"
        )
    ended = {lane: said for lane in lanes if (said := _ended(lane, history))}
    for named in messages:
        if all(lane in ended for lane in named):
            return RecipientReading(
                refusal="msg-recipients-ended -- every recipient has ended: "
                + "; ".join(ended[lane] for lane in named)
                + "; fix: send it to a lane that is still open, such as the parent"
            )
    if not ended:
        return RecipientReading()
    return RecipientReading(note="ended recipients: " + "; ".join(ended.values()))


__all__: list[str] = ["LANE_ROW_TYPES", "RecipientReading", "check_recipients"]
