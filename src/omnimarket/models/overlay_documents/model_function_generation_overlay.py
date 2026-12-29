# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The stored settings of node_function_generation_orchestrator. No default: the value lives in the store only."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelFunctionGenerationRunLimits(BaseModel):
    """The limits a stored run holds. A run stored before the test wait carries none and is not trusted."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    max_tries_without_progress: int = Field(ge=1)
    max_unserved_calls: int = Field(
        ge=1, description="Calls of one task without an answer that end the run."
    )
    max_call_wait_seconds: int = Field(
        ge=1, description="Time a sent command may stay unanswered before it counts."
    )
    max_test_wait_seconds: int | None = Field(default=None, ge=1)


class ModelFunctionGenerationOverlay(ModelFunctionGenerationRunLimits):
    """The stored settings as a start reads them: every one is required."""

    max_test_wait_seconds: int = Field(
        ge=1,
        description="Longest time a test command is asked again, counted from its first asking.",
    )


__all__ = ["ModelFunctionGenerationOverlay", "ModelFunctionGenerationRunLimits"]
