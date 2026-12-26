# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Construct the handler bound to node_record_summary_fact_check_compute."""

from __future__ import annotations

from omnimarket.nodes.node_record_summary_fact_check_compute.handlers.handler_record_summary_fact_check import (
    HandlerRecordSummaryFactCheck,
)

__all__ = ["create_handler_record_summary_fact_check"]


def create_handler_record_summary_fact_check() -> HandlerRecordSummaryFactCheck:
    """Build the node handler."""
    return HandlerRecordSummaryFactCheck()
