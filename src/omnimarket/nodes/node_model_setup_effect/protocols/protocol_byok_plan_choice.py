# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The plan that a customer's key goes under (OMN-26688 AC14)."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from omnimarket.handlers.routing.byok_plan_detection import ModelByokPlanDetection
from omnimarket.models.model_byok_plan_choice import (
    ModelByokPlanChoice,
    ModelByokPlanChoiceRequest,
)


@runtime_checkable
class ProtocolByokPlanChoice(Protocol):
    """Weighs the named plan and what the provider said of the key."""

    def handle(self, request: ModelByokPlanChoiceRequest) -> ModelByokPlanChoice: ...

    def choose(
        self, named: str | None, detection: ModelByokPlanDetection
    ) -> ModelByokPlanChoice: ...
