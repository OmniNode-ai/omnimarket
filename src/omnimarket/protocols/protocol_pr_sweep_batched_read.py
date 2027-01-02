# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Container key of the batched read behind the merged-state reader (OMN-28672)."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from omnimarket.models.model_pr_sweep_conclusion import (
    ModelPrNodeStatesBatchedRequest,
    ModelPrNodeStatesBatchedResult,
)


@runtime_checkable
class ProtocolPrSweepBatchedRead(Protocol):
    def handle(
        self, request: ModelPrNodeStatesBatchedRequest
    ) -> ModelPrNodeStatesBatchedResult: ...


__all__ = ["ProtocolPrSweepBatchedRead"]
