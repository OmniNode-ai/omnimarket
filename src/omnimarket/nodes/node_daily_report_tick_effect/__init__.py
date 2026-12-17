# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Daily better-than-yesterday report tick effect node (OMN-27562)."""

from omnimarket.nodes.node_daily_report_tick_effect.handlers.handler_daily_report_tick import (
    HandlerDailyReportTick,
)


class NodeDailyReportTickEffect(HandlerDailyReportTick):
    """ONEX entrypoint for one daily report tick."""


__all__ = ["HandlerDailyReportTick", "NodeDailyReportTickEffect"]
