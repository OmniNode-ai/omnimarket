# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Container key of the conclusion rule of the pull request sweep (OMN-28672)."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from omnimarket.models.model_pr_sweep_conclusion import (
    ModelPrSweepConclusionRequest,
    ModelPrSweepConclusionResult,
)


@runtime_checkable
class ProtocolPrSweepConclusion(Protocol):
    def handle(
        self, request: ModelPrSweepConclusionRequest
    ) -> ModelPrSweepConclusionResult: ...


__all__ = ["ProtocolPrSweepConclusion"]
