# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Say what a check before the start could have said about one job (OMN-28584)."""

from __future__ import annotations

from omnimarket.nodes.node_rsd_early_check_compute.models.model_rsd_early_check import (
    ModelEarlyCheckResult,
    ModelStartPapers,
)
from omnimarket.nodes.node_rsd_early_check_compute.services.early_rules import (
    check_early,
)


class HandlerRsdEarlyCheck:
    """One job's start papers in, its findings out."""

    def handle(self, request: ModelStartPapers) -> ModelEarlyCheckResult:
        return check_early(request)
