# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The three local checks of one recorded contract file (OMN-28584). Observation only."""

from __future__ import annotations

from omnimarket.models.model_rsd_recorded_contract import ModelRsdRecordedContract
from omnimarket.nodes.node_rsd_early_check_compute.models.model_rsd_local_check import (
    ModelLocalCheckResult,
)
from omnimarket.nodes.node_rsd_early_check_compute.services.local_rules import (
    check_local,
)


class HandlerRsdLocalCheck:
    """One recorded contract in, three findings out."""

    def handle(self, request: ModelRsdRecordedContract) -> ModelLocalCheckResult:
        return check_local(request)
