# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ``config.provider_price_refresh`` block of the contract."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelProviderPriceRefreshConfig(BaseModel):
    """When the lists are read, and how long the database may take."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    job_id: str
    run_interval_seconds: int = Field(ge=60)
    retry_seconds: int = Field(ge=60)
    database_timeout_seconds: int = Field(ge=1)
