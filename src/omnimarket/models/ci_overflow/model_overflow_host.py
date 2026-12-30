# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""ModelOverflowHost of the CI overflow decision."""

from __future__ import annotations

from pydantic import AwareDatetime, BaseModel, ConfigDict


class ModelOverflowHost(BaseModel):
    """One host's latest reading, already judged against the bars."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    host: str
    is_over: bool
    seen_at: AwareDatetime
    measured_at: AwareDatetime | None = None


__all__ = ["ModelOverflowHost"]
