# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""ModelOverflowLoad of the CI overflow decision."""

from __future__ import annotations

from pydantic import AwareDatetime, BaseModel, ConfigDict

from omnimarket.models.ci_overflow.model_overflow_host import ModelOverflowHost
from omnimarket.models.ci_overflow.model_overflow_measured import (
    ModelOverflowMeasured,
)
from omnimarket.models.ci_overflow.model_overflow_terms import ModelOverflowTerms


class ModelOverflowLoad(BaseModel):
    """The host readings and since when they have been overtaxed."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    hosts: tuple[ModelOverflowHost, ...]
    overtaxed_since: AwareDatetime | None
    last_recovery_at: AwareDatetime | None
    terms: ModelOverflowTerms | None = None
    judged_at: AwareDatetime | None = None
    measured: tuple[ModelOverflowMeasured, ...] = ()


__all__ = ["ModelOverflowLoad"]
