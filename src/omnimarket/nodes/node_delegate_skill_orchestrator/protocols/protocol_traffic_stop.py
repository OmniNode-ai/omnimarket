# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Says whether a standing traffic stop holds a delegation request."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from omnimarket.nodes.node_delegate_skill_orchestrator.models.model_traffic_stop import (
    ModelTrafficStopRequest,
    ModelTrafficStopVerdict,
)


@runtime_checkable
class ProtocolTrafficStop(Protocol):
    """Says whether a standing traffic stop holds a delegation request."""

    async def handle(
        self, request: ModelTrafficStopRequest
    ) -> ModelTrafficStopVerdict: ...
