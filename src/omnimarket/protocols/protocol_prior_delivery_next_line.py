# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The prior-delivery look's next_line decision, as the effect asks for it from the container (OMN-28678)."""

from __future__ import annotations

from typing import Protocol

from omnimarket.models.model_prior_delivery_look import (
    ModelPriorDeliveryNextLineComputeRequest,
    ModelPriorDeliveryNextLineComputeResult,
)


class ProtocolPriorDeliveryNextLine(Protocol):
    def handle(
        self, request: ModelPriorDeliveryNextLineComputeRequest
    ) -> ModelPriorDeliveryNextLineComputeResult: ...
