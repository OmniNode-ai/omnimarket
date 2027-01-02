# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The contract-named worktree reader for the code edit port."""

from omnimarket.nodes.node_delegated_code_edit_orchestrator.handlers.handler_diff_evidence import (
    HandlerDiffEvidence,
)
from omnimarket.nodes.node_delegated_code_edit_orchestrator.handlers.handler_read_worktree_diff import (
    HandlerReadWorktreeDiff,
)

DIFF_EVIDENCE = HandlerDiffEvidence()
READ_WORKTREE_DIFF = HandlerReadWorktreeDiff()

__all__ = ["DIFF_EVIDENCE", "READ_WORKTREE_DIFF"]
