# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One scheduled run: settings from the store and contract defaults, the private-minutes watch, one run line."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta

from omnimarket.nodes.node_private_hosted_minutes_watch_effect.models import (
    ModelHostedMinutesWatchRequest,
)

from ..models import (
    ModelHostedMinutesScheduledRequest,
    ModelHostedMinutesScheduledResult,
    ModelHostedMinutesScheduledSettings,
)
from ..protocols import ProtocolHostedMinutesWatch
from ..settings import INCLUDED_MINUTES, load_settings


def _stamp(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class HandlerHostedMinutesWatchScheduled:
    """Runs the private hosted minutes watch with the 50,000 limit and the 80 percent alert, settings from the store."""

    def __init__(
        self,
        *,
        watch: ProtocolHostedMinutesWatch,
        settings_loader: Callable[[], ModelHostedMinutesScheduledSettings]
        | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._settings_loader = settings_loader or load_settings
        self._clock = clock or (lambda: datetime.now(UTC))
        self._watch = watch

    def handle(
        self, request: ModelHostedMinutesScheduledRequest
    ) -> ModelHostedMinutesScheduledResult:
        loaded = self._settings_loader()
        settings = loaded.model_copy(
            update={"state_dir": loaded.state_dir.expanduser()}
        )
        now = self._clock()
        day: date = request.day or (now.astimezone(UTC).date() - timedelta(days=1))
        overdue = self._overdue(settings, now)
        watch = self._watch.handle(
            ModelHostedMinutesWatchRequest(
                org=settings.org, day=day, state_dir=settings.state_dir
            )
        )
        line = (
            f"hosted-minutes-watch job={settings.job_id} day={day} "
            f"minutes={watch.private_month_minutes:g} limit={INCLUDED_MINUTES} "
            f"percent={watch.percent_used:g} alert={watch.alert} "
            f"ledger={'written' if watch.ledger_written else 'failed'} "
            f"overdue={str(overdue).lower()}"
        )
        return ModelHostedMinutesScheduledResult(
            job_id=settings.job_id,
            day=day,
            private_month_minutes=watch.private_month_minutes,
            limit_minutes=INCLUDED_MINUTES,
            percent_used=watch.percent_used,
            alert=watch.alert,
            ledger_written=watch.ledger_written,
            overdue=overdue,
            run_line=line,
        )

    @staticmethod
    def _overdue(settings: ModelHostedMinutesScheduledSettings, now: datetime) -> bool:
        """True when the previous run's heartbeat is older than the interval plus the grace, read before this run writes."""
        try:
            beat = json.loads((settings.state_dir / "last-run.json").read_text("utf-8"))
            last = datetime.strptime(beat["ran_at"], "%Y-%m-%dT%H:%M:%SZ").replace(
                tzinfo=UTC
            )
        except (OSError, ValueError, KeyError, TypeError):
            return False
        bound = timedelta(
            seconds=settings.run_interval_seconds + settings.grace_seconds
        )
        return now.astimezone(UTC) - last > bound
