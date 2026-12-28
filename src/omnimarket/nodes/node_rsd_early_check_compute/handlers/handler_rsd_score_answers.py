# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Join truth to frozen answers and count them (OMN-28584)."""

from __future__ import annotations

from omnimarket.nodes.node_rsd_early_check_compute.models.model_rsd_observed import (
    ModelScore,
    ModelScoreRequest,
)
from omnimarket.nodes.node_rsd_early_check_compute.services.scoring import score


class HandlerRsdScoreAnswers:
    def handle(self, request: ModelScoreRequest) -> ModelScore:
        return score(request)
