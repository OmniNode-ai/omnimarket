# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""ModelOverflowTerms of the CI overflow reducer."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class ModelOverflowTerms(BaseModel):
    """The terms a host reading is judged under. Compared field by field."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    runner_hosts: tuple[str, ...]
    min_hosts: int
    load_bar: float
    pressure_bar: float | None
    max_age_seconds: int


__all__ = ["ModelOverflowTerms"]
