# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Find the newest hourly ticket list ``linear-<UTC date>.json`` and refuse one that cannot be used (OMN-28003)."""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path

_SNAPSHOT_NAME = re.compile(r"linear-\d{4}-\d{2}-\d{2}\.json")


class SnapshotUnreadError(Exception):
    """The ticket snapshot could not be read; the text is the reason."""


def newest_snapshot(
    directories: tuple[Path, ...], now: datetime, max_age_s: int
) -> Path:
    """The newest ``linear-<date>.json`` of the declared directories, readable and fresh."""
    found = [
        path
        for directory in directories
        for path in directory.glob("linear-*.json")
        if _SNAPSHOT_NAME.fullmatch(path.name)
    ]
    if not found:
        raise SnapshotUnreadError("no linear-<date>.json in the snapshot directory")
    newest = max(found, key=lambda path: path.name)
    try:
        with newest.open("rb") as handle:
            handle.read(1)
        age = now.timestamp() - newest.stat().st_mtime
    except OSError as exc:
        raise SnapshotUnreadError(
            f"{newest.name} not readable ({type(exc).__name__})"
        ) from exc
    if age > max_age_s:
        raise SnapshotUnreadError(
            f"stale: {newest.name} is {int(age // 3600)} hours old"
        )
    return newest


__all__ = ["SnapshotUnreadError", "newest_snapshot"]
