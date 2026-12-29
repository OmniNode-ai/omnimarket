# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Is this landing row to be read in this interval? One rule, one function (OMN-28437).

Time is cut into intervals of the stored length, counted from the epoch, the
same slots the tick-driven schedule nodes use. A row is read once per numbered
interval: it is due when the interval of ``now`` is later than the interval of
its newest reading.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from omnimarket.models.model_pr_landing_reading_due import (
    ModelPrLandingReadingDueRequest,
)

__all__ = ["interval_number", "reading_is_due"]

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_TERMINAL_STATES: frozenset[str] = frozenset({"MERGED", "CLOSED"})


def interval_number(moment: datetime, interval: timedelta) -> int:
    """The number of the interval ``moment`` falls in."""
    return (moment - _EPOCH) // interval


def reading_is_due(request: ModelPrLandingReadingDueRequest) -> bool:
    """True when the row is to be read in the interval that holds ``now``."""
    if request.state in _TERMINAL_STATES or request.effect_in_flight:
        return False
    if request.interval is None:
        return False
    if request.last_read_at is None:
        return True
    return interval_number(request.now, request.interval) > interval_number(
        request.last_read_at, request.interval
    )
