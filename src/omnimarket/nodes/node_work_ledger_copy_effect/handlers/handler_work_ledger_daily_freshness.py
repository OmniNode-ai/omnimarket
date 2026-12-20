# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The daily snapshot's freshness check: the newest verified copy must be younger than the bound (OMN-27588, AC1).

A run that never starts leaves no failed run to report, so the check reads the store host's own markers and
alarms on age. A store that cannot be read is stale, never fresh.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from omnimarket.nodes.node_work_ledger_copy_effect.models import (
    EnumFreshnessOutcome,
    ModelFreshnessRequest,
    ModelFreshnessResult,
)
from omnimarket.nodes.node_work_ledger_copy_effect.protocols import (
    CopyStepError,
    ProtocolDailyFreshnessReporter,
    ProtocolDailyVerifiedStore,
)

_STAMP = "%Y%m%dT%H%M%SZ"


class HandlerWorkLedgerDailyFreshness:
    def __init__(
        self,
        *,
        store: ProtocolDailyVerifiedStore,
        reporter: ProtocolDailyFreshnessReporter,
        max_age: timedelta,
    ) -> None:
        self._store = store
        self._reporter = reporter
        self._max_age = max_age

    def handle(self, request: ModelFreshnessRequest) -> ModelFreshnessResult:
        result = self._judge(request.now)
        self._reporter.report_freshness(result)
        return result

    def _judge(self, now: datetime) -> ModelFreshnessResult:
        try:
            newest = self._store.newest_verified()
        except CopyStepError as exc:
            return ModelFreshnessResult(
                outcome=EnumFreshnessOutcome.STALE,
                newest_verified=None,
                age_seconds=None,
                detail=f"the store host could not be read: {exc}",
            )
        if newest is None:
            return ModelFreshnessResult(
                outcome=EnumFreshnessOutcome.NONE_VERIFIED,
                newest_verified=None,
                age_seconds=None,
                detail="the store holds no verified copy",
            )
        taken = datetime.strptime(newest, _STAMP).replace(tzinfo=UTC)
        age = now - taken
        if age > self._max_age:
            return ModelFreshnessResult(
                outcome=EnumFreshnessOutcome.STALE,
                newest_verified=newest,
                age_seconds=int(age.total_seconds()),
                detail=f"the newest verified copy {newest} is {int(age.total_seconds())} s old, the bound is {int(self._max_age.total_seconds())} s",
            )
        return ModelFreshnessResult(
            outcome=EnumFreshnessOutcome.FRESH,
            newest_verified=newest,
            age_seconds=int(age.total_seconds()),
            detail=f"the newest verified copy {newest} is {int(age.total_seconds())} s old",
        )
