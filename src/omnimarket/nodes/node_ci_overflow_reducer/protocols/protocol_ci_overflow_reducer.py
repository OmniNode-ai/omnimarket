# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Protocol of node_ci_overflow_reducer."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from omnimarket.models.ci_overflow import (
    ModelOverflowReduceRequest,
    ModelOverflowReduction,
)


@runtime_checkable
class ProtocolCiOverflowReducer(Protocol):
    """One new state from one event and the stored state."""

    def handle(self, request: ModelOverflowReduceRequest) -> ModelOverflowReduction: ...


__all__ = ["ProtocolCiOverflowReducer"]
