# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The query node's health item: a detached consumer or a backlog is never healthy (OMN-26609).

After a dev restart the answerer sat detached and then backlogged for about three hours while the
node read healthy. ``evaluate_query_health`` judges one reading of each lane (partitions assigned
to its consumer, consumer group lag, age of the oldest pending request) against the bounds the
contract declares under ``work_ledger_query.health``. A lane that is missing from a reading is
detached: an unread lane is never healthy.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import timedelta
from enum import StrEnum
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from omnimarket.nodes.node_work_ledger_query_effect.handlers.work_ledger_contract import (
    read_contract,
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
