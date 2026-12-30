# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Bind the watcher facts node's pure triage port."""

from omnimarket.nodes.node_pr_landing_watcher_facts_effect.protocols.protocol_watcher_facts import (
    StaleSummaryClassifier,
)
from omnimarket.nodes.node_pr_lifecycle_triage_compute.handlers.handler_classify_stale_summary import (
    stale_summary_of,
)

CLASSIFY_STALE_SUMMARY: StaleSummaryClassifier = stale_summary_of
