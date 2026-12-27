# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Local ONEX wrapper for node_repo_commit_checks_compute."""

from omnimarket.nodes.node_repo_commit_checks_compute.handlers.handler_repo_commit_checks import (
    HandlerRepoCommitChecks,
)


class NodeRepoCommitChecksCompute(HandlerRepoCommitChecks):
    """ONEX entry-point wrapper for HandlerRepoCommitChecks."""


__all__ = ["HandlerRepoCommitChecks", "NodeRepoCommitChecksCompute"]
