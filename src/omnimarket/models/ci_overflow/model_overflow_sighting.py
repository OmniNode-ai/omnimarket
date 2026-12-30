# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""ModelOverflowSighting of the CI overflow reducer."""

from __future__ import annotations

from pydantic import AwareDatetime, BaseModel, ConfigDict

from omnimarket.models.ci_overflow.model_overflow_seen_run import ModelOverflowSeenRun


class ModelOverflowSighting(BaseModel):
    """One seen run and when it was received."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    run: ModelOverflowSeenRun
    at: AwareDatetime


__all__ = ["ModelOverflowSighting"]
