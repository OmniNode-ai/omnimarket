# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Reads the length limit a request states for the whole answer."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from omnimarket.nodes.node_delegation_quality_gate_reducer.models.model_stated_limit import (
    ModelStatedLimitRequest,
    ModelStatedLimits,
)


@runtime_checkable
class ProtocolStatedLimit(Protocol):
    """Reads the length limit a request states for the whole answer."""

    def handle(self, request: ModelStatedLimitRequest) -> ModelStatedLimits: ...
