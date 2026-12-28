# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The one-open-claim decision, as the ledger append step asks for it from the container (OMN-28694)."""

from __future__ import annotations

from typing import Protocol

from omnimarket.models.model_lane_open_claim import (
    ModelLaneOpenClaimComputeRequest,
    ModelLaneOpenClaimComputeResult,
)


class ProtocolLaneOpenClaim(Protocol):
    def handle(
        self, request: ModelLaneOpenClaimComputeRequest
    ) -> ModelLaneOpenClaimComputeResult: ...
