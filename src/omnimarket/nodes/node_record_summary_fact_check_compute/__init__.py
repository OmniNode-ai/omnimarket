# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Local ONEX wrapper for node_record_summary_fact_check_compute."""

from omnimarket.nodes.node_record_summary_fact_check_compute.handlers.handler_record_summary_fact_check import (
    HandlerRecordSummaryFactCheck,
)


class NodeRecordSummaryFactCheckCompute(HandlerRecordSummaryFactCheck):
    """ONEX entry-point wrapper for HandlerRecordSummaryFactCheck."""


__all__ = ["HandlerRecordSummaryFactCheck", "NodeRecordSummaryFactCheckCompute"]
