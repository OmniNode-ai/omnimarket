# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ticket cell of an alarm row: the owning ticket, or a plain statement that none owns it."""

from __future__ import annotations

#: What a row says when no open ticket owns the thing the alarm watches. It never falls back to an umbrella.
NO_OWNER_CELL = "owner=none (no open ticket owns what this alarm watches)"


def ticket_cell(ticket: str | None) -> str:
    """``ticket=OMN-n`` for a declared owner, else the no-owner statement."""
    return f"ticket={ticket}" if ticket else NO_OWNER_CELL
