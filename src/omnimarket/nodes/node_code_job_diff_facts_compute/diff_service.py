# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Shared stateless handler for diff evidence."""

from omnimarket.nodes.node_code_job_diff_facts_compute.handlers.handler_code_job_diff_facts_compute import (
    HandlerCodeJobDiffFactsCompute,
)

CODE_JOB_DIFF_FACTS = HandlerCodeJobDiffFactsCompute()

__all__ = ["CODE_JOB_DIFF_FACTS"]
