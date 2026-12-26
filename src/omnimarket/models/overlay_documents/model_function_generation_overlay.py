# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The stored settings of node_function_generation_orchestrator. No default: the value lives in the store only."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelFunctionGenerationOverlay(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    max_tries_without_progress: int = Field(ge=1)
    max_unserved_calls: int = Field(
        ge=1, description="Calls of one task without an answer that end the run."
    )
    max_call_wait_seconds: int = Field(
        ge=1, description="Time a sent command may stay unanswered before it counts."
    )
    min_paired_cases: int | None = Field(
        default=None,
        ge=1,
        description=(
            "Paired tasks a study needs before its score counts. Unread, no piece "
            "is left out by a score."
        ),
    )


__all__ = ["ModelFunctionGenerationOverlay"]
