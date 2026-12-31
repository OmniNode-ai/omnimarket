# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The stored setting ``landing_window``. No value lives in code or in a contract."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.models.pr_landing_window.model_pr_landing_window_grant import (
    ModelPrLandingWindowGrant,
)


class ModelPrLandingWindowSetting(BaseModel):
    """While ``active`` the lander writes to GitHub only through a window."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    active: bool
    store_connect_timeout_seconds: int = Field(gt=0, description="Unit: seconds.")
    grant: ModelPrLandingWindowGrant | None = Field(
        default=None, description="The one merge allowed now; null allows none."
    )


class ModelPrLandingWindowStrictSetting(ModelPrLandingWindowSetting):
    """The same record as a merge reads it: no word or number stands for another."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)


class ModelPrLandingWindowStoredSetting(ModelPrLandingWindowSetting):
    """The document and the revision it was read at, from one read. The revision names one issue of the grant."""

    revision: int = Field(gt=0)
