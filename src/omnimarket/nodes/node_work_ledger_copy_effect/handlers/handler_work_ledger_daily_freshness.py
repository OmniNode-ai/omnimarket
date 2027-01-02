# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The daily snapshot's freshness check: the newest verified copy must be younger than the bound (OMN-27588, AC1, AC6).

A run that never starts leaves no failed run to report, so the check reads the store host's own markers and
alarms on age: the ledger's copy, and the copy of every store in ``LAB_STORES`` under the same bound. A store that
cannot be read is stale, never fresh, and does not stop the others from being read.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from omnimarket.nodes.node_work_ledger_copy_effect.models import (
    EnumFreshnessOutcome,
    ModelFreshnessRequest,
    ModelFreshnessResult,
    ModelStoreFreshness,
)
from omnimarket.nodes.node_work_ledger_copy_effect.models.model_work_ledger_store_snapshot import (
    LAB_STORES,
)
from omnimarket.nodes.node_work_ledger_copy_effect.protocols import (
    CopyStepError,
    ProtocolDailyFreshnessReporter,
    ProtocolDailyVerifiedStore,
    ProtocolLaneVerifiedMarkers,
    ProtocolStoreVerifiedMarkers,
)

_STAMP = "%Y%m%dT%H%M%SZ"


class HandlerWorkLedgerDailyFreshness:
    def __init__(
        self,
        *,
        store: ProtocolDailyVerifiedStore,
        stores: ProtocolStoreVerifiedMarkers | None,
        reporter: ProtocolDailyFreshnessReporter,
        max_age: timedelta,
        lanes: ProtocolLaneVerifiedMarkers | None,
        lane_max_age: timedelta | None = None,
    ) -> None:
        self._store = store
        self._stores = stores
        self._reporter = reporter
        self._max_age = max_age
        self._lanes = lanes
        self._lane_max_age = lane_max_age or max_age

    def handle(self, request: ModelFreshnessRequest) -> ModelFreshnessResult:
        result = self._with_stores(self._judge(request.now), request.now)
        self._reporter.report_freshness(result)
        return result

    def _with_stores(
        self, ledger: ModelFreshnessResult, now: datetime
    ) -> ModelFreshnessResult:
        names = LAB_STORES if self._stores is None else self._stores.declared_stores()
        stores = (
            *(
                self._judge_store(self._stores, self._max_age, name, now)
                for name in names
            ),
            *self._judge_lanes(now),
        )
        bad = [s.store for s in stores if s.outcome is not EnumFreshnessOutcome.FRESH]
        if not bad:
            return ledger.model_copy(update={"stores": stores})
        return ledger.model_copy(
            update={
                "stores": stores,
                "outcome": (
                    EnumFreshnessOutcome.STORES_STALE
                    if ledger.outcome is EnumFreshnessOutcome.FRESH
                    else ledger.outcome
                ),
                "detail": f"no verified copy under the bound of {', '.join(bad)}; ledger: {ledger.detail}",
            }
        )

    def _judge_lanes(self, now: datetime) -> tuple[ModelStoreFreshness, ...]:
        lanes = self._lanes
        if lanes is None:
            return ()
        listing = lanes.unlisted_databases()
        return (
            *(
                self._judge_store(lanes, self._lane_max_age, name, now)
                for name in lanes.declared_stores()
            ),
            *(
                ModelStoreFreshness(
                    store=name,
                    outcome=EnumFreshnessOutcome.UNLISTED,
                    newest_verified=None,
                )
                for name in listing.unlisted
            ),
            *(
                ModelStoreFreshness(
                    store=f"{lane}.*",
                    outcome=EnumFreshnessOutcome.STALE,
                    newest_verified=None,
                )
                for lane in listing.unread
            ),
        )

    def _judge_store(
        self,
        stores: ProtocolStoreVerifiedMarkers | None,
        max_age: timedelta,
        name: str,
        now: datetime,
    ) -> ModelStoreFreshness:
        def end(
            outcome: EnumFreshnessOutcome, newest: str | None = None
        ) -> ModelStoreFreshness:
            return ModelStoreFreshness(
                store=name, outcome=outcome, newest_verified=newest
            )

        if stores is None:
            return end(EnumFreshnessOutcome.NOT_DECLARED)
        try:
            newest = stores.newest_verified(name)
            if newest is None:
                return end(EnumFreshnessOutcome.NONE_VERIFIED)
            age = now - datetime.strptime(newest, _STAMP).replace(tzinfo=UTC)
        except (CopyStepError, ValueError):
            return end(EnumFreshnessOutcome.STALE)
        if age > max_age:
            return end(EnumFreshnessOutcome.STALE, newest)
        return end(EnumFreshnessOutcome.FRESH, newest)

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
