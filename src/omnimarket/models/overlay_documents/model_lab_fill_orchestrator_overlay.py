# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The stored settings of node_lab_fill_orchestrator. No default: the value lives in the store only."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelLabFillOrchestratorOverlay(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    not_taken_after_seconds: int = Field(
        ge=1, description="Time a sent unit may wait for a worker to take it."
    )


__all__ = ["ModelLabFillOrchestratorOverlay"]
