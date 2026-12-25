# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the PR watcher's state file and queue-status's trend file say, or None where they say nothing usable."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path

from .alarm_io import parse_stamp

_HOUR = timedelta(hours=1)


def read_watcher_tick(path: Path) -> datetime | None:
    """The PR watcher's last complete refresh (OMN-19998), or None when unreadable."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return parse_stamp(str(data.get("last_tick") or ""))
    except (OSError, ValueError, AttributeError, TypeError):
        return None


def read_trend(path: Path) -> datetime | None:
    """The newest point queue-status wrote, or None when the file says nothing usable."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        points = [data.get("last") or {}, *(data.get("history") or [])]
        stamps = [
            parse_stamp(str(p["ts"]))
            for p in points
            if isinstance(p, dict) and "ts" in p
        ]
    except (OSError, ValueError, AttributeError, TypeError):
        return None
    known = [s for s in stamps if s is not None]
    return max(known) if known else None


def read_merges(path: Path, now: datetime) -> tuple[int | None, int | None]:
    """(merges in the hour before ``now``, open non-draft PRs) from the PR watcher state, or
    (None, None) when the state says nothing usable."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        merges = data["merges"].values()
        prs = data["prs"].values()
        stamps = [parse_stamp(str(m.get("merged_at") or "")) for m in merges]
        open_prs = sum(
            1
            for p in prs
            if (p.get("facts") or {}).get("state") == "OPEN"
            and not (p.get("facts") or {}).get("draft")
        )
    except (OSError, ValueError, KeyError, AttributeError, TypeError):
        return None, None
    return sum(
        1 for at in stamps if at is not None and now - _HOUR < at <= now
    ), open_prs


__all__ = ["read_merges", "read_trend", "read_watcher_tick"]
