# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Protocol of node_ci_overflow_compute."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from omnimarket.models.ci_overflow import (
    ModelOverflowDecision,
    ModelOverflowDecisionRequest,
)


@runtime_checkable
class ProtocolCiOverflowCompute(Protocol):
    """One decision from one request."""

    def handle(
        self, request: ModelOverflowDecisionRequest
    ) -> ModelOverflowDecision: ...

    def decide(
        self, request: ModelOverflowDecisionRequest
    ) -> ModelOverflowDecision: ...


__all__ = ["ProtocolCiOverflowCompute"]
