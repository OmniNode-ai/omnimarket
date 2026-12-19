# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A start that ended on the host's own state (exit 75) is the host's fault, not one of the line's sends.

The runner exits 75 when the placed host cannot answer (its PR watcher state is older than its limit, for one): the lane
never wrote a CLAIM. The queue reopens such a line without spending a send, and refuses it after ``max_host_state_ends``
ends in a row (``max_host_state_ends`` of the bounds), so a permanent fault of the host cannot reopen a line forever.
"""

from __future__ import annotations

import os
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

HOST_STATE_EXIT = str(os.EX_TEMPFAIL)


def _cells(raw: str) -> dict[str, str]:
    cells: dict[str, str] = {}
    for cell in raw.split(" | "):
        key, sep, value = cell.partition("=")
        if sep and key.strip() and key.strip() not in cells:
            cells[key.strip()] = value.strip()
    return cells


def digest_entries(rows: Iterable[Mapping[str, Any]], stamp_of: Any) -> list[list[str]]:
    """``[lane, stamp, status]`` for each STATUS row that carries ``exit=75``; ``status`` is the row's status text."""
    found: list[list[str]] = []
    for row in rows:
        if row["row_type"] != "STATUS":
            continue
        cells = _cells(str(row["raw_row"]))
        if cells.get("exit") == HOST_STATE_EXIT:
            status = cells.get("status") or f"exit={HOST_STATE_EXIT}"
            found.append([str(row["row_lane"]), stamp_of(row), status])
    return found


def newest(entries: Sequence[Sequence[str]]) -> dict[str, tuple[datetime, str]]:
    """Each lane's newest host-state end as ``(time, status)``; an entry whose stamp cannot be read is left out."""
    out: dict[str, tuple[datetime, str]] = {}
    for lane, stamp, status in entries:
        try:
            at = datetime.strptime(stamp.strip(), "%Y-%m-%dT%H:%M:%SZ").replace(
                tzinfo=UTC
            )
        except ValueError:
            continue
        if lane not in out or at >= out[lane][0]:
            out[lane] = (at, status)
    return out


def reopen_reason(status: str) -> str:
    return f"never-started: host-state end (exit 75, {status})"


def refusal_reason(ends: int, status: str) -> str:
    return f"host-state ends after {ends} in a row, last status: {status}"
