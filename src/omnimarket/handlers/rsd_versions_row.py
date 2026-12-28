# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ledger STATUS row that carries the RSD version lines, written and read in one place (OMN-28205).

node_rsd_arm_outcomes_compute's daily tick writes it; node_standup_milestone_effect prints the newest one. A report line
holds `` | `` itself, which would split a ledger cell, so each line is one cell with ``; `` in its place.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

STATE_CELL = "state=rsd-versions"
_STAMP = "%Y-%m-%dT%H:%M:%SZ"
#: A report line starts with one of these; an arm or baseline line does not.
_VERSION_STARTS = ("rsd=", "rsd versions verdict")
#: A version line's cell is prefixed, so no reader takes ``rsd=2 ...`` for the row's own ``rsd=`` cell.
_LINE_PREFIX = "version "
_ROW_RE = re.compile(r"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z) \| STATUS \| (.*)")


def rsd_versions_row(lines: Sequence[str], lane: str, at: datetime) -> str:
    """The STATUS row over the version lines and verdict among ``lines``; empty when there is none."""
    cells = [
        (_LINE_PREFIX if line.startswith("rsd=") else "") + line.replace(" | ", "; ")
        for line in lines
        if line.startswith(_VERSION_STARTS)
    ]
    if not cells:
        return ""
    return " | ".join(
        (
            at.astimezone(UTC).strftime(_STAMP),
            "STATUS",
            f"lane={lane}",
            STATE_CELL,
            *cells,
        )
    )


def newest_rsd_versions_lines(
    reader_output: str, now: datetime, max_age_hours: float
) -> list[str]:
    """The newest version row of a ledger reader's output as printed lines, or that none is young enough."""
    best: tuple[datetime, list[str]] | None = None
    for line in reader_output.splitlines():
        row = _ROW_RE.search(line)
        if row is None:
            continue
        cells = row[2].split(" | ")
        if STATE_CELL not in cells:
            continue
        at = datetime.strptime(row[1], _STAMP).replace(tzinfo=UTC)
        if best is None or at >= best[0]:
            best = (
                at,
                [
                    cell.removeprefix(_LINE_PREFIX)
                    for cell in cells
                    if cell.startswith((_LINE_PREFIX, _VERSION_STARTS[1]))
                ],
            )
    if best is None or now - best[0] > timedelta(hours=max_age_hours):
        return [f"rsd versions: no row was written in the last {max_age_hours:g} hours"]
    return [
        f"rsd versions, row of {best[0].strftime(_STAMP)}:",
        *(f"  {cell}" for cell in best[1]),
    ]
