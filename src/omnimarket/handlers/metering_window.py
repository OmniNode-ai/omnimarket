# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The time bounds of a stored metering window (moved out of the metering command)."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from typing import Literal


def window_bounds(
    window_kind: Literal["day", "all"], window_start: str
) -> tuple[datetime | None, datetime | None]:
    if window_kind == "all":
        return None, None
    start = datetime.combine(date.fromisoformat(window_start), time.min, tzinfo=UTC)
    return start, start + timedelta(days=1)


__all__ = ["window_bounds"]
