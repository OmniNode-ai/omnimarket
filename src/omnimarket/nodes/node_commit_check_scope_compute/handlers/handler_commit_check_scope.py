# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which files a commit is checked on."""

from __future__ import annotations

from ..models.model_commit_check_scope import (
    ModelCommitCheckScopeRequest,
    ModelCommitCheckScopeResult,
)


class NodeCompute:
    """Base class of the generated node."""


class CommitCheckScope(NodeCompute):
    """Handler of the CommitCheckScope node."""

    def handle(
        self, request: ModelCommitCheckScopeRequest
    ) -> ModelCommitCheckScopeResult:
        return decide(request)


def decide(request: ModelCommitCheckScopeRequest) -> ModelCommitCheckScopeResult:
    if request.merge_parent is not None:
        staged_set = set(request.staged)
        files = sorted(
            {f for f in request.differs_from_merge_parent if f in staged_set}
        )
        return ModelCommitCheckScopeResult(files=files, reason="merge")
    if request.staged:
        return ModelCommitCheckScopeResult(
            files=sorted(set(request.staged)), reason="staged"
        )
    combined = set(request.changed) | set(request.untracked)
    if combined:
        return ModelCommitCheckScopeResult(
            files=sorted(combined), reason="working_tree"
        )
    return ModelCommitCheckScopeResult(files=[], reason="nothing")
