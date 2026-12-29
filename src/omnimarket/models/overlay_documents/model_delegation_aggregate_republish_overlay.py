# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Model the settings store validates the ``delegation_aggregate_republish`` overlay document through (OMN-23369).

Two settings: the seconds in which one tenant's delegation aggregate views are read and published at most once,
and the seconds a snapshot may go unpublished before it is named. An absent value names neither.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelDelegationAggregateRepublishOverlay(BaseModel):
    """The ``delegation_aggregate_republish`` overlay document."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    interval_seconds: float | None = Field(default=None, gt=0)
    max_unpublished_seconds: float | None = Field(default=None, gt=0)


__all__ = ["ModelDelegationAggregateRepublishOverlay"]
