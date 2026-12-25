# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ticket cell of an alarm row: the owning ticket, or the alarm's own row ticket plus a plain statement."""

from __future__ import annotations

#: The ticket a row carries when no ticket owns what the alarm watches. The row grammar refuses a
#: FRICTION row with no ticket cell, so such a row was never written (OMN-24052 AC9). It is written
#: as ``existing=``, never ``ticket=``, so it records the row and claims no owner for the thing watched.
UNOWNED_ROW_TICKET = "OMN-24052"

#: What a row says beside that cell: no open ticket owns the thing the alarm watches.
NO_OWNER_CELL = "owner=none (no open ticket owns what this alarm watches)"


def ticket_cell(ticket: str | None) -> str:
    """``ticket=OMN-n`` for a declared owner, else ``existing=`` and the no-owner statement."""
    return (
        f"ticket={ticket}"
        if ticket
        else f"existing={UNOWNED_ROW_TICKET} | {NO_OWNER_CELL}"
    )
