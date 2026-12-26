# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the work record's rows say about a lab reading's reader and about who wrote a ticket's change (OMN-28329)."""

from __future__ import annotations

from datetime import datetime

# Cells only a lane that delivered code carries: its pull request or the head it pushed.
_WRITING_CELLS = ("pr=", "opened-pr=", "head=")


def _cells(row: str) -> list[str]:
    return [cell.strip() for cell in row.split("\n", 1)[0].split("|")]


def lane_started_at(rows: tuple[str, ...], lane: str) -> datetime | None:
    """The time of the lane's first row. None when the rows hold no CLAIM of it, so its first row was not read."""
    stamps: list[datetime] = []
    claimed = False
    for row in rows:
        cells = [cell.strip() for cell in row.split("\n", 1)[0].split("|")]
        if len(cells) < 3 or not {f"lane={lane}", f"from={lane}"} & set(cells[2:]):
            continue
        try:
            stamp = datetime.fromisoformat(cells[0])
        except ValueError:
            continue
        if stamp.tzinfo is None:
            continue
        stamps.append(stamp)
        claimed = claimed or cells[1] == "CLAIM"
    return min(stamps) if claimed else None


def writing_lanes(rows: tuple[str, ...], ticket_id: str) -> tuple[str, ...]:
    """The lanes that wrote the ticket's change: those of a row naming the ticket that carries a pull request or a head.

    A lane that only claimed the ticket to read it names neither, so it is not an author.
    """
    lanes: set[str] = set()
    for row in rows:
        cells = _cells(row)[2:]
        if f"ticket={ticket_id}" not in cells:
            continue
        if not any(
            cell.startswith(prefix) and cell[len(prefix) :] not in ("", "none")
            for cell in cells
            for prefix in _WRITING_CELLS
        ):
            continue
        for cell in cells:
            name, _, value = cell.partition("=")
            if name in ("lane", "from") and value:
                lanes.add(value)
                break
    return tuple(sorted(lanes))


__all__ = ["lane_started_at", "writing_lanes"]
