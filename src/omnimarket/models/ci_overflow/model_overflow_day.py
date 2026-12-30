# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""ModelOverflowDay of the CI overflow reducer."""

from __future__ import annotations

from datetime import date

from pydantic import BaseModel, ConfigDict


class ModelOverflowDay(BaseModel):
    """One UTC day's counts."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    day: date
    runs: int
    estimated_micro_usd: int
    closed_estimated_micro_usd: int


__all__ = ["ModelOverflowDay"]
