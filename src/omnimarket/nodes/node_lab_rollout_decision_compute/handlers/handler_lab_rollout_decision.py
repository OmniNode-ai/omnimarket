# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lab rollout decision node's handler (OMN-27589): handle(request) -> result, through the shared decision."""

from __future__ import annotations

from omnimarket.handlers.lab_rollout_decision import decide_lab_rollout
from omnimarket.models.lab_rollout.model_lab_rollout_decision import (
    ModelLabRolloutDecisionRequest,
    ModelLabRolloutDecisionResult,
)


class HandlerLabRolloutDecision:
    """Newest tag, at most one roll, and the staleness alarms."""

    def handle(
        self, request: ModelLabRolloutDecisionRequest
    ) -> ModelLabRolloutDecisionResult:
        return decide_lab_rollout(request)


__all__: list[str] = ["HandlerLabRolloutDecision"]
