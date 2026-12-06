# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ruling-citation guard, ported into the reducer's judge (OMN-19609; the rule is OMN-22478).

A RELEASE or HOLD whose ``ruling=`` cell cites no RULING row's stamp is refused: the landing controller
reads that cell as the stamp of a RULING row, so a citation of a moment no RULING carries lifts nothing.
The known stamps are read once, and only when the payload holds such a row. A RULING earlier in the same
payload counts. The refusal text and its rule name are the file judge's.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import datetime

from omnimarket.handlers.ledger_row_grammar import LANE_TOKEN, STAMP, parse_row

RULING_CITING_TYPES = frozenset({"RELEASE", "HOLD"})
NEAREST_RULING_STAMPS = 3
_RULING_ROW_STAMP_RE = re.compile(rf"(?m)^({STAMP}) \| RULING \|")
_RULING_CITATION_RE = re.compile(rf"^(?P<stamp>{STAMP})(?:-{LANE_TOKEN})?$")


def ruling_stamps_in(text: str) -> frozenset[str]:
    """The stamp of every RULING row in ``text``."""
    return frozenset(_RULING_ROW_STAMP_RE.findall(text))


def _nearest_stamps(stamp: str, known: frozenset[str]) -> list[str]:
    def distance(other: str) -> float:
        try:
            return abs(
                (
                    datetime.strptime(other, "%Y-%m-%dT%H:%M:%SZ")
                    - datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ")
                ).total_seconds()
            )
        except ValueError:
            return float("inf")

    return sorted(known, key=lambda other: (distance(other), other))[
        :NEAREST_RULING_STAMPS
    ]


def ruling_citation_refusal(
    payload: str, known_stamps: Callable[[], frozenset[str]], ledger_name: str
) -> str | None:
    """The refusal for a RELEASE or HOLD whose ``ruling=`` cites no RULING row, or None."""
    rows = [row for row in map(parse_row, payload.splitlines()) if row is not None]
    if not any(
        row.row_type in RULING_CITING_TYPES and row.fields.get("ruling") for row in rows
    ):
        return None
    known = known_stamps()
    for number, row in enumerate(rows, start=1):
        if row.row_type == "RULING":
            known = known | {row.stamp}
            continue
        if row.row_type not in RULING_CITING_TYPES:
            continue
        for value in row.fields.get("ruling", []):
            for item in (part.strip() for part in value.split(",")):
                match = _RULING_CITATION_RE.match(item)
                stamp = match.group("stamp") if match else None
                if stamp is not None and stamp in known:
                    continue
                near = (
                    ", ".join(_nearest_stamps(stamp or row.stamp, known))
                    or "none on this ledger"
                )
                what = (
                    f"ruling={item} names no RULING row on {ledger_name}"
                    if stamp is not None
                    else f"ruling={item} is not the stamp of a RULING row (<YYYY-MM-DDTHH:MM:SSZ>)"
                )
                return (
                    f"OMN-22478 ruling citation rejected append to {ledger_name} -- row {number} "
                    f"({row.row_type}): {what}, so the landing controller would read it as lifting "
                    "nothing. Copy the stamp from the RULING row itself. "
                    f"Nearest real RULING stamps: {near}. Nothing was written."
                )
    return None


__all__: list[str] = ["ruling_citation_refusal", "ruling_stamps_in"]
