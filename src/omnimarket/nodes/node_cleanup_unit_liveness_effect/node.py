# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Declarative entry point for the cleanup unit liveness node (OMN-26097)."""

from __future__ import annotations

from pathlib import Path

from omnimarket.nodes.node_cleanup_unit_liveness_effect.handlers.handler_cleanup_unit_liveness import (
    HandlerCleanupUnitLiveness,
)
from omnimarket.nodes.node_cleanup_unit_liveness_effect.models.model_cleanup_unit_liveness import (
    ModelCleanupUnitLivenessRequest,
    ModelCleanupUnitLivenessResult,
)


class NodeCleanupUnitLivenessEffect:
    contract_path = Path(__file__).with_name("contract.yaml")

    def __init__(self) -> None:
        self.handler = HandlerCleanupUnitLiveness()

    def handle(
        self, request: ModelCleanupUnitLivenessRequest
    ) -> ModelCleanupUnitLivenessResult:
        return self.handler.handle(request)
