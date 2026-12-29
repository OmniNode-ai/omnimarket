# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Finds the places where an answer disclaims itself."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from omnimarket.nodes.node_delegation_quality_gate_reducer.models.model_accuracy_disclaimer import (
    ModelAccuracyDisclaimerRequest,
    ModelAccuracyDisclaimerResult,
)


@runtime_checkable
class ProtocolAccurate(Protocol):
    """Finds the places where an answer disclaims itself."""

    def handle(
        self, request: ModelAccuracyDisclaimerRequest
    ) -> ModelAccuracyDisclaimerResult: ...
