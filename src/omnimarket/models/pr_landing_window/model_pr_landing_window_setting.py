# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The stored setting ``landing_window``. No value lives in code or in a contract."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelPrLandingWindowSetting(BaseModel):
    """While ``active`` the lander writes to GitHub only through a window."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    active: bool
    store_connect_timeout_seconds: int = Field(gt=0, description="Unit: seconds.")


class ModelPrLandingWindowStrictSetting(ModelPrLandingWindowSetting):
    """The same record as a merge reads it: no word or number stands for another."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)
