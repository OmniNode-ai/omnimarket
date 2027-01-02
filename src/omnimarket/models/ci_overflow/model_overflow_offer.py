# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""ModelOverflowOffer of the CI overflow reducer."""

from __future__ import annotations

from datetime import date

from pydantic import BaseModel, ConfigDict

from omnimarket.models.ci_overflow.model_overflow_events import ModelDecided
from omnimarket.models.ci_overflow.model_overflow_load import ModelOverflowLoad


class ModelOverflowOffer(BaseModel):
    """What the reducer knows at the commit of a decision."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    event: ModelDecided
    day: date
    places_left: int
    load: ModelOverflowLoad
    cost_places_left: int | None = None


__all__ = ["ModelOverflowOffer"]
