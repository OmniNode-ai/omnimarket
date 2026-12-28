# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""Published snapshot for one cost or savings event."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict


class ModelCostSummarySnapshot(BaseModel):
    """Single-event cost summary snapshot published by the reducer."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    snapshot_type: Literal["cost_summary"] = "cost_summary"
    window: str
    # None when the consumed event carries no time of its own.
    snapshot_timestamp_minute: str | None
    total_estimated_cost_usd: str
    total_savings_usd: str
    source_event_count: int = 1


__all__ = ["ModelCostSummarySnapshot"]
