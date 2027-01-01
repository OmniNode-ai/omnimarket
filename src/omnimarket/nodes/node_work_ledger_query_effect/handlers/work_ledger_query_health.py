# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The query node's health item: a detached consumer or a backlog is never healthy (OMN-26609).

After a dev restart the answerer sat detached and then backlogged for about three hours while the
node read healthy. ``evaluate_query_health`` judges one reading of each lane (partitions assigned
to its consumer, consumer group lag, age of the oldest pending request) against the bounds the
contract declares under ``work_ledger_query.health``. A lane that is missing from a reading is
detached: an unread lane is never healthy.

``WorkerLoad`` is the second reading (OMN-24239): how many of the member's workers are busy and
whether requests are waiting past their time limit. A service with every worker busy read healthy,
because nothing told the health item about its workers.
"""

from __future__ import annotations

import contextlib
import threading
from collections.abc import Iterator, Mapping
from datetime import datetime, timedelta
from enum import StrEnum
from functools import cache
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from omnimarket.nodes.node_work_ledger_query_effect.handlers.work_ledger_contract import (
    read_contract,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.work_ledger_query_reader import (
    load_reader_concurrency,
)

LANES = ("point", "window")


class EnumQueryHealthStatus(StrEnum):
    HEALTHY = "healthy"
    DETACHED = "detached"
    BACKLOGGED = "backlogged"


class ModelQueryHealthBounds(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    max_lag: int
    max_pending_age_seconds: float


class ModelQueryHealth(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    status: EnumQueryHealthStatus
    detail: str


def load_query_health_bounds(contract_path: Path) -> ModelQueryHealthBounds:
    """The contract's ``work_ledger_query.health`` bounds (both positive)."""
    contract = read_contract(contract_path)
    section = (contract.get("work_ledger_query") or {}).get("health") or {}
    bounds = ModelQueryHealthBounds(
        max_lag=section["max_lag"],
        max_pending_age_seconds=section["max_pending_age_seconds"],
    )
    if bounds.max_lag <= 0 or bounds.max_pending_age_seconds <= 0:
        raise ValueError("work_ledger_query.health bounds must be positive")
    return bounds


def evaluate_query_health(
    *,
    assigned_partitions: Mapping[str, int],
    lag: Mapping[str, int],
    oldest_pending_age: timedelta,
    bounds: ModelQueryHealthBounds,
) -> ModelQueryHealth:
    """Detached beats backlogged beats healthy; the detail names each lane at fault."""
    detached = [lane for lane in LANES if assigned_partitions.get(lane, 0) <= 0]
    if detached:
        return ModelQueryHealth(
            status=EnumQueryHealthStatus.DETACHED,
            detail="no partition assigned to the consumer of lane(s): "
            + ", ".join(detached),
        )
    over = [lane for lane in LANES if lag.get(lane, 0) > bounds.max_lag]
    reasons = [f"lane {lane} lag {lag[lane]} over {bounds.max_lag}" for lane in over]
    age_s = oldest_pending_age.total_seconds()
    if age_s > bounds.max_pending_age_seconds:
        reasons.append(
            f"oldest pending request {round(age_s)} s over {bounds.max_pending_age_seconds:g} s"
        )
    if reasons:
        return ModelQueryHealth(
            status=EnumQueryHealthStatus.BACKLOGGED, detail="; ".join(reasons)
        )
    return ModelQueryHealth(
        status=EnumQueryHealthStatus.HEALTHY, detail="within bounds"
    )


class WorkerLoad:
    """One process's workers: how many are busy, since when all were, and the last late request.

    Full is unhealthy only with a sign that requests wait past their limit: a request that had
    already passed its caller's limit when it was taken, or every worker busy for longer than
    ``max_pending_age_seconds``, so whatever queued when the last one filled has waited that long.
    """

    def __init__(self, *, workers: int, bounds: ModelQueryHealthBounds) -> None:
        self._workers = workers
        self._bound = timedelta(seconds=bounds.max_pending_age_seconds)
        self._lock = threading.Lock()
        self._busy = 0
        self._full_since: datetime | None = None
        self._last_late: datetime | None = None

    @contextlib.contextmanager
    def serving(self, now: datetime) -> Iterator[None]:
        """Count one worker busy for the time a request is being served."""
        with self._lock:
            self._busy += 1
            if self._busy >= self._workers and self._full_since is None:
                self._full_since = now
        try:
            yield
        finally:
            with self._lock:
                self._busy -= 1
                if self._busy < self._workers:
                    self._full_since = None

    def late(self, now: datetime) -> None:
        """A request was taken after its caller's time limit had passed."""
        with self._lock:
            self._last_late = now

    def health(self, now: datetime) -> ModelQueryHealth:
        with self._lock:
            if self._full_since is not None:
                full = f"all {self._workers} workers busy"
                if self._last_late is not None and now - self._last_late <= self._bound:
                    return ModelQueryHealth(
                        status=EnumQueryHealthStatus.BACKLOGGED,
                        detail=f"{full} and a request was taken past its time limit",
                    )
                if now - self._full_since > self._bound:
                    return ModelQueryHealth(
                        status=EnumQueryHealthStatus.BACKLOGGED,
                        detail=(
                            f"{full} for {round((now - self._full_since).total_seconds())} s,"
                            f" over {self._bound.total_seconds():g} s"
                        ),
                    )
        return ModelQueryHealth(
            status=EnumQueryHealthStatus.HEALTHY, detail="within bounds"
        )


_MEMBER_LOAD_LOCK = threading.Lock()


@cache
def _load_of(contract_path: Path) -> WorkerLoad:
    return WorkerLoad(
        workers=load_reader_concurrency(contract_path).max_in_flight_records,
        bounds=load_query_health_bounds(contract_path),
    )


def member_worker_load(contract_path: Path) -> WorkerLoad:
    """The one load of this process: the runtime builds a handler per route, and both count here.

    The lock keeps the first requests, served at once, from each building their own.
    """
    with _MEMBER_LOAD_LOCK:
        return _load_of(contract_path)


def forget_member_worker_loads() -> None:
    """Start the next request from an empty count."""
    _load_of.cache_clear()
