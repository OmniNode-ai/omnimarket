# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Construct the handler bound to node_repo_commit_checks_compute."""

from __future__ import annotations

from omnimarket.nodes.node_repo_commit_checks_compute.handlers.handler_repo_commit_checks import (
    HandlerRepoCommitChecks,
)

__all__ = ["create_handler_repo_commit_checks"]


def create_handler_repo_commit_checks() -> HandlerRepoCommitChecks:
    """Build the node handler; it takes no dependency."""
    return HandlerRepoCommitChecks()
