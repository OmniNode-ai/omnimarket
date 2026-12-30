# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""ModelOverflowReduction of the CI overflow reducer."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from omnimarket.models.ci_overflow.model_overflow_reduced import ModelOverflowReduced
from omnimarket.models.ci_overflow.model_overflow_state import ModelOverflowState


class ModelOverflowReduction(BaseModel):
    """What the pure function returns."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    state: ModelOverflowState
    reduced: ModelOverflowReduced


__all__ = ["ModelOverflowReduction"]
