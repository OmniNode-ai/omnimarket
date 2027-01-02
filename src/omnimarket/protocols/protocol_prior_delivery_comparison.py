# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The shared prior-delivery comparison, as a caller asks for it from the container (OMN-28678)."""

from __future__ import annotations

from typing import Protocol

from omnimarket.models.model_prior_delivery_comparison import (
    ModelPriorDeliveryComparisonRequest,
    ModelPriorDeliveryComparisonResult,
)


class ProtocolPriorDeliveryComparison(Protocol):
    def handle(
        self, request: ModelPriorDeliveryComparisonRequest
    ) -> ModelPriorDeliveryComparisonResult: ...
