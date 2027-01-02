# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which plan a customer's key goes under, once the provider was asked (OMN-26688).

A named plan says where the key goes, not what kind of key it is. So the provider is
asked in both cases, and this is the one place that weighs the two for the command line
and for the cloud. A plan that a customer may not use is refused by the callers.
"""

from __future__ import annotations

from omnimarket.handlers.routing.byok_plan_detection import ModelByokPlanDetection
from omnimarket.models.model_byok_plan_choice import (
    ModelByokPlanChoice,
    ModelByokPlanChoiceRequest,
)


class HandlerByokPlanChoice:
    """The named plan comes first, then the one that the provider's answers show."""

    def handle(self, request: ModelByokPlanChoiceRequest) -> ModelByokPlanChoice:
        found = request.detection
        plan = request.named or found.plan
        return ModelByokPlanChoice(
            plan=plan,
            to_check=tuple(name for name in (found.refused_plan, plan) if name),
            model=found.model if plan == found.plan else None,
            lacks_credit=any(
                probe.plan == plan and probe.verdict == "no_credit"
                for probe in found.probes
            ),
        )

    def choose(
        self, named: str | None, detection: ModelByokPlanDetection
    ) -> ModelByokPlanChoice:
        """``handle`` for a caller that has just asked the provider."""
        return self.handle(ModelByokPlanChoiceRequest(named=named, detection=detection))


__all__: list[str] = ["HandlerByokPlanChoice"]
