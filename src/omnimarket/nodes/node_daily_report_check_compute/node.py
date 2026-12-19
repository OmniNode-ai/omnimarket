# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Declarative compute node for the daily report check; the contract routes to the handler."""

from __future__ import annotations

from omnibase_core.nodes.node_compute import NodeCompute

from omnimarket.nodes.node_daily_report_check_compute.models import (
    ModelDailyReportCheckRequest,
    ModelDailyReportCheckResult,
)


class NodeDailyReportCheckCompute(
    NodeCompute[ModelDailyReportCheckRequest, ModelDailyReportCheckResult]
):
    """Thin shell: HandlerDailyReportCheck, bound in contract.yaml, owns the logic."""


__all__ = ["NodeDailyReportCheckCompute"]
