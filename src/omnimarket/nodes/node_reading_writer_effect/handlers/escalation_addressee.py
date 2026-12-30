# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Who the owner escalation may be addressed to, and which earlier MSGs count against it (OMN-27744).

An owner MSG written to a name no lane answers to is spent for good: the key dedupe read it as delivered. The
addressee must show a ledger row of its own (``lane=`` or ``from=``) in the last day before a MSG is appended, and a
key counts only the MSGs already addressed to that same lane.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import datetime, timedelta

from omnimarket.nodes.node_reading_writer_effect.protocols import (
    ModelLedgerQuery,
    ModelLedgerRead,
)

#: How far back a row of the addressee shows it is a live lane.
LIVE_WINDOW_HOURS = 24
#: How far back a MSG with the same piece-and-reason key is looked for before another is appended.
KEY_LOOKBACK_DAYS = 30
#: The row types a lane writes under its own name, each with the cell that names the lane on it.
_LIVE_PROBES = (
    ("MSG", "from"),
    ("ACK", "from"),
    ("STATUS", "lane"),
    ("TERMINAL", "lane"),
    ("CLAIM", "lane"),
)

LedgerRead = Callable[[ModelLedgerQuery], ModelLedgerRead]


def addressee_refusal(read: LedgerRead, to: str, now: datetime) -> str:
    """``""`` when a row of the last day carries ``lane=<to>`` or ``from=<to>``, else the refusal the WINDOW line shows.

    A ledger that cannot be read refuses too, under its own name: nothing is appended into a mailbox that was not seen live.
    """
    for row_type, cell in _LIVE_PROBES:
        answer = read(
            ModelLedgerQuery(
                since=now - timedelta(hours=LIVE_WINDOW_HOURS),
                until=now + timedelta(seconds=1),
                row_type=row_type,
                term=f"{cell}={to} |",
            )
        )
        if answer.error is not None:
            return f"refused:addressee-unreadable:{to}"
        if any(row.cells.get(cell) == to for row in answer.rows):
            return ""
    return f"refused:addressee-not-live:{to}"


def key_already_sent(read: LedgerRead, key: str, to: str, now: datetime) -> bool:
    """True when a MSG with this key addressed to ``to`` is on the ledger, or the read failed (nothing is appended)."""
    known = read(
        ModelLedgerQuery(
            since=now - timedelta(days=KEY_LOOKBACK_DAYS),
            until=now + timedelta(seconds=1),
            row_type="MSG",
            term=f"key={key}",
        )
    )
    return known.error is not None or any(
        row.cells.get("to") == to for row in known.rows
    )


def escalation_request_id(key: str, to: str) -> str:
    """The bus request id of one owner MSG: per key and addressee, so a key first sent to another lane is a new request."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"unowned-reading|{key}|{to}"))
