# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""ModelOverflowReduceRequest of the CI overflow reducer."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from omnimarket.models.ci_overflow.model_overflow_events import ModelOverflowEvent
from omnimarket.models.ci_overflow.model_overflow_state import ModelOverflowState


class ModelOverflowReduceRequest(BaseModel):
    """The typed request of the handler. A state of None means no row yet."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    state: ModelOverflowState | None
    event: ModelOverflowEvent


__all__ = ["ModelOverflowReduceRequest"]
