# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""ModelOverflowMeasured of the CI overflow reducer."""

from __future__ import annotations

from pydantic import AwareDatetime, BaseModel, ConfigDict


class ModelOverflowMeasured(BaseModel):
    """The greatest measured_at ever accepted for a host."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    host: str
    measured_at: AwareDatetime


__all__ = ["ModelOverflowMeasured"]
