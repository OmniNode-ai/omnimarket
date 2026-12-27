# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the work ledger says about a copy: a HOLD on it, and rows that name it."""

from __future__ import annotations

import re
from collections.abc import Collection, Sequence
from datetime import UTC, datetime

from omnimarket.handlers.ledger_row_grammar import Row, hold_release_state, parse_row

#: Rows the lease itself writes about a copy are not use of it.
OWN_LANE = "lab-copy-lease"


def parse_stamp(value: str | None) -> datetime | None:
    """A UTC stamp as the ledger and the lease write it, or None."""
    for fmt in ("%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%dT%H:%MZ"):
        try:
            return datetime.strptime(value or "", fmt).replace(tzinfo=UTC)
        except ValueError:
            continue
    return None


def _names(text: str, namespace: str) -> bool:
    return (
        re.search(rf"(?<![A-Za-z0-9-]){re.escape(namespace)}(?![A-Za-z0-9-])", text)
        is not None
    )


def parsed_rows(lines: Sequence[str]) -> list[Row]:
    return [row for row in (parse_row(line) for line in lines) if row is not None]


def live_hold(
    rows: Sequence[Row],
    namespace: str,
    cluster_surfaces: Collection[str],
    now: datetime,
) -> str | None:
    """The first HOLD in force on the copy or on the whole cluster, or None.

    A HOLD lapses only by its own readable ``until=`` or a RELEASE that names its id. An
    ``until=`` that cannot be parsed keeps it in force.
    """
    releases = [row for row in rows if row.row_type == "RELEASE"]
    for hold in rows:
        if hold.row_type != "HOLD":
            continue
        if not (
            hold.value("surface") in cluster_surfaces or _names(hold.text, namespace)
        ):
            continue
        until = parse_stamp(hold.value("until"))
        if (until is not None and until <= now) or hold_release_state(hold, releases)[
            0
        ]:
            continue
        return f"HOLD {hold.stamp} lane={hold.value('lane')}"
    return None


def named_since(rows: Sequence[Row], namespace: str, since: datetime) -> str | None:
    """The newest row since ``since`` that names the copy, or None."""
    for row in reversed(rows):
        stamp = parse_stamp(row.stamp)
        if (
            stamp is not None
            and stamp >= since
            and row.value("lane") != OWN_LANE
            and _names(row.text, namespace)
        ):
            return f"ledger {row.row_type} {row.stamp} lane={row.value('lane')}"
    return None
