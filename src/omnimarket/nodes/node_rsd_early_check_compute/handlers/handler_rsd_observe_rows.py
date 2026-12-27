# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Freeze the answers of every row of a frozen manifest (OMN-28584)."""

from __future__ import annotations

from omnimarket.nodes.node_rsd_early_check_compute.models.model_rsd_observed import (
    ModelAnswers,
    ModelObserveRequest,
)
from omnimarket.nodes.node_rsd_early_check_compute.services.observation import observe


class HandlerRsdObserveRows:
    def handle(self, request: ModelObserveRequest) -> ModelAnswers:
        return observe(request)
