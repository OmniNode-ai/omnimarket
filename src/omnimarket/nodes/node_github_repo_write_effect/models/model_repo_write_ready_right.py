# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The contract's ``ready_right`` declaration (OMN-28340)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelRepoWriteReadyRight(BaseModel):
    """Lane patterns that may mark ready, and the automations that open as they ask."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    lanes: tuple[str, ...] = Field(min_length=1)
    automations: tuple[str, ...] = Field(min_length=1)


__all__: list[str] = ["ModelRepoWriteReadyRight"]
