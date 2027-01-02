# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The diff of one worktree, with a failed git read surfaced (OMN-28279)."""

from __future__ import annotations

from pathlib import Path

from omnimarket.nodes.node_delegated_code_edit_orchestrator import READ_WORKTREE_DIFF


def read_worktree_diff(root: Path, env: dict[str, str]) -> str:
    """Read path evidence with the text that existing diff consumers expect."""
    return READ_WORKTREE_DIFF.handle(root, env)


__all__ = ["read_worktree_diff"]
