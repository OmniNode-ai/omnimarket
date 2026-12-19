# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lab dev build decision node's handler (OMN-27641): handle(request) -> result, through the shared decision."""

from __future__ import annotations

from omnimarket.handlers.lab_dev_build_decision import decide_lab_dev_build
from omnimarket.models.lab_dev_build import (
    ModelLabDevBuildDecisionRequest,
    ModelLabDevBuildDecisionResult,
)


class HandlerLabDevBuildDecision:
    """Build a dev head not yet built, skip one that is, hold when the base has no onex-api image."""

    def handle(
        self, request: ModelLabDevBuildDecisionRequest
    ) -> ModelLabDevBuildDecisionResult:
        return decide_lab_dev_build(request)


__all__: list[str] = ["HandlerLabDevBuildDecision"]
