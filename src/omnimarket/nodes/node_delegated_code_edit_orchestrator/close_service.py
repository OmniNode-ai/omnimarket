# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The contract-named close handler of this node, prebuilt for the announcer (OMN-28875)."""

from omnimarket.nodes.node_delegated_code_edit_orchestrator.handlers.handler_code_job_close import (
    HandlerCodeJobClose,
)

CODE_JOB_CLOSE = HandlerCodeJobClose()

__all__ = ["CODE_JOB_CLOSE"]
