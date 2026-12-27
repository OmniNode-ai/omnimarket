# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""Typed input event for cost summary projection snapshots."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from pydantic import AliasChoices, BaseModel, ConfigDict, Field


class ModelCostSummaryProjectionEvent(BaseModel):
    """Cost and savings event fields consumed by the cost summary reducer."""

    model_config = ConfigDict(frozen=True, extra="ignore", populate_by_name=True)

    estimated_cost_usd: Decimal = Field(
        default=Decimal("0"),
        ge=0,
        validation_alias=AliasChoices(
            "estimated_cost_usd",
            "estimatedCostUsd",
            "total_cost_usd",
            "totalCostUsd",
            "cost_usd",
            "cloud_cost_usd",
            "cloudCostUsd",
        ),
    )
    # A savings estimate is cloud minus local cost, so it can be negative.
    savings_usd: Decimal = Field(
        default=Decimal("0"),
        validation_alias=AliasChoices("savings_usd", "savingsUsd"),
    )
    window: str = Field(default="latest")
    timestamp: datetime | str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "snapshot_timestamp_minute",
            "snapshotTimestampMinute",
            "event_timestamp",
            "eventTimestamp",
            "timestamp_iso",
            "timestamp",
            "emitted_at",
        ),
    )


__all__ = ["ModelCostSummaryProjectionEvent"]
