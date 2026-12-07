# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The bounds every scheduled Temporal run and activity declares, so a stuck run ends and the next tick runs.

A schedule with overlap policy Skip drops every tick while its previous run is open. A run whose workflow task is never
polled (the worker's checkout lacks the node, the worker is down) or whose activity never returns stays open for ever
unless the start declares an execution timeout. ``schedule_execution_timeout`` is that timeout for a recurring schedule:
shorter than the interval, so the run is over before the next tick. ``ACTIVITY_SCHEDULE_TO_START`` ends an activity no
worker picks up. The start-to-close timeout ends one that runs but never returns, and a heartbeat timeout ends one
whose worker went away.
"""

from __future__ import annotations

from datetime import timedelta

# An activity no worker has started within this long fails (it is not retried: the task queue is unpolled).
ACTIVITY_SCHEDULE_TO_START: timedelta = timedelta(minutes=10)
# A workflow with no recurring interval (a signal-with-start run) still ends.
DEFAULT_EXECUTION_TIMEOUT: timedelta = timedelta(hours=2)


def schedule_execution_timeout(every: timedelta) -> timedelta:
    """The execution timeout of a run started every ``every``: nine tenths of it, so the next tick finds the run closed."""
    if every <= timedelta(0):
        raise ValueError("a schedule interval must be positive")
    return every * 9 // 10
