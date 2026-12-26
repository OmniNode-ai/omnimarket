# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Model the settings store validates the ``plans_today`` overlay document through (OMN-28308).

The one setting: the most delegation calls a plans-today batch has in flight at once. No number is shipped; with no
record the batch sends one call at a time.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, StrictInt


class ModelPlansTodayOverlay(BaseModel):
    """The ``plans_today`` overlay document."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    summary_in_flight: StrictInt | None = Field(default=None, ge=1)


__all__ = ["ModelPlansTodayOverlay"]
