# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The stored time limit of one test run of the generation loop (OMN-28423)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelFunctionGenerationTestOverlay(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    test_timeout_seconds: int = Field(ge=1)


__all__ = ["ModelFunctionGenerationTestOverlay"]
