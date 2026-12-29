# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The facts that decide whether a landing row is due for its next reading (OMN-28437)."""

from __future__ import annotations

from datetime import datetime, timedelta

from pydantic import BaseModel, ConfigDict


class ModelPrLandingReadingDueRequest(BaseModel):
    """One row as the reading decision sees it; ``interval`` None is an unread setting."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    state: str
    effect_in_flight: bool
    last_read_at: datetime | None
    now: datetime
    interval: timedelta | None


__all__: list[str] = ["ModelPrLandingReadingDueRequest"]
