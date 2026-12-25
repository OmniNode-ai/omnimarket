# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The projection lag alarm rule (OMN-27557), pure: no I/O, the time comes from the request.

FIRES when the readings reach back to ``sustained_minutes`` before the check (one reading at or before
that time) and every reading from that time on is above ``lag_bound_events``. A reading at or below the
bound anywhere in the window clears it. A window the readings do not cover, or a newest reading older
than ``max_reading_age_minutes``, does not fire: it answers the cause, so an unread group is never read
as a lagging one. The reading at the boundary itself counts: lag equal to the bound is not above it.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from omnimarket.models.projection_lag.model_projection_lag_alarm import (
    ModelProjectionLagAlarmRequest,
    ModelProjectionLagAlarmResult,
)


class HandlerProjectionLagAlarm:
    """Answer whether one group's lag has stayed above its bound for the sustained window."""

    def handle(
        self, request: ModelProjectionLagAlarmRequest
    ) -> ModelProjectionLagAlarmResult:
        window_start = request.checked_at - timedelta(minutes=request.sustained_minutes)
        readings = sorted(
            (r for r in request.readings if r.observed_at <= request.checked_at),
            key=lambda r: r.observed_at,
        )
        in_window = [r for r in readings if r.observed_at >= window_start]
        latest = readings[-1] if readings else None

        def answer(
            fire: bool, cause: str, since: datetime | None = None
        ) -> ModelProjectionLagAlarmResult:
            return ModelProjectionLagAlarmResult(
                fire=fire,
                cause=cause,
                consumer_group=request.consumer_group,
                topic=request.topic,
                readings_in_window=len(in_window),
                latest_lag_events=latest.lag_events if latest else None,
                above_bound_since=since,
                dedupe_key=f"projection-lag:{request.consumer_group}:{request.topic}",
            )

        if latest is None:
            return answer(False, "no lag reading")
        if request.checked_at - latest.observed_at > timedelta(
            minutes=request.max_reading_age_minutes
        ):
            return answer(False, "newest lag reading is stale")
        anchor = [r for r in readings if r.observed_at <= window_start]
        if not anchor:
            return answer(
                False, "readings do not reach back to the start of the window"
            )
        window = [anchor[-1], *in_window]
        if any(r.lag_events <= request.lag_bound_events for r in window):
            return answer(False, "lag at or below the bound inside the window")
        return answer(
            True,
            f"lag above {request.lag_bound_events} events for "
            f"{request.sustained_minutes} minutes (latest {latest.lag_events})",
            since=window[0].observed_at,
        )


__all__ = ["HandlerProjectionLagAlarm"]
