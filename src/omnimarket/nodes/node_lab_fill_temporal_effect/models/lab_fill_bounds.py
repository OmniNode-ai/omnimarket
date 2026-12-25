# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The bounds the lab fill run declares, so a stuck run ends and the next tick runs."""

from __future__ import annotations

from datetime import timedelta

# An activity no worker has started within this long fails (it is not retried: the task queue is unpolled).
ACTIVITY_SCHEDULE_TO_START: timedelta = timedelta(minutes=10)


def schedule_execution_timeout(every: timedelta) -> timedelta:
    """Nine tenths of the interval, so the next tick finds the run closed (overlap policy Skip drops a tick otherwise)."""
    if every <= timedelta(0):
        raise ValueError("a schedule interval must be positive")
    return every * 9 // 10
