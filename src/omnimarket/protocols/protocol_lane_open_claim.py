# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The decisions around one open CLAIM per lane name, as the ledger append step asks for them from the container (OMN-28694)."""

from __future__ import annotations

from typing import Protocol

from omnimarket.models.model_lane_open_claim import (
    ModelLaneOpenClaimCompletionComputeRequest,
    ModelLaneOpenClaimCompletionComputeResult,
    ModelLaneOpenClaimComputeRequest,
    ModelLaneOpenClaimComputeResult,
    ModelLaneOpenClaimHistoryComputeRequest,
    ModelLaneOpenClaimHistoryComputeResult,
    ModelLaneOpenClaimPlanComputeRequest,
    ModelLaneOpenClaimPlanComputeResult,
)


class ProtocolLaneOpenClaim(Protocol):
    def handle(
        self, request: ModelLaneOpenClaimComputeRequest
    ) -> ModelLaneOpenClaimComputeResult: ...


class ProtocolLaneOpenClaimPlan(Protocol):
    def handle(
        self, request: ModelLaneOpenClaimPlanComputeRequest
    ) -> ModelLaneOpenClaimPlanComputeResult: ...


class ProtocolLaneOpenClaimHistory(Protocol):
    def handle(
        self, request: ModelLaneOpenClaimHistoryComputeRequest
    ) -> ModelLaneOpenClaimHistoryComputeResult: ...


class ProtocolLaneOpenClaimCompletion(Protocol):
    def handle(
        self, request: ModelLaneOpenClaimCompletionComputeRequest
    ) -> ModelLaneOpenClaimCompletionComputeResult: ...
