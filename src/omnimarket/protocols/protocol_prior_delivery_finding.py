# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The prior-delivery look's finding decision, as the effect asks for it from the container (OMN-28678)."""

from __future__ import annotations

from typing import Protocol

from omnimarket.models.model_prior_delivery_look import (
    ModelPriorDeliveryFindingComputeRequest,
    ModelPriorDeliveryFindingComputeResult,
)


class ProtocolPriorDeliveryFinding(Protocol):
    def handle(
        self, request: ModelPriorDeliveryFindingComputeRequest
    ) -> ModelPriorDeliveryFindingComputeResult: ...
