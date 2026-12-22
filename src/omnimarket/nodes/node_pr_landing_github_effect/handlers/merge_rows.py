# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The merge row and the merge event of the landing pass's merge at head (OMN-27676).

A merge at head is the effect's arm of a PR GitHub reports mergeable now, which sends
``mergePullRequest``; on a merge queue base it is the enqueue. ``merge_row`` folds the typed
result into the controller's ``merge`` outcome words, and ``repo_merged_event`` builds the
clone-refresh merge event of a merge this pass made.
"""

from __future__ import annotations

from datetime import datetime

from omnimarket.github_landing.github_landing_requests import MERGE_AT_HEAD_MUTATION
from omnimarket.models.model_repo_merged import ModelRepoMerged
from omnimarket.nodes.node_pr_landing_github_effect.handlers.ghops_rows import (
    ModelGhopsRow,
)
from omnimarket.nodes.node_pr_landing_github_effect.models import (
    EnumPrLandingGithubMode,
    EnumPrLandingGithubOperation,
    ModelPrLandingGithubCompleted,
    ModelPrLandingGithubFailed,
)

MERGE_EVENT_SOURCE = "landing_pass"


def _sent_merge(result: ModelPrLandingGithubCompleted) -> bool:
    return result.mode is EnumPrLandingGithubMode.ENFORCE and any(
        (r.body or {}).get("query") == MERGE_AT_HEAD_MUTATION for r in result.requests
    )


def merge_row(
    result: ModelPrLandingGithubCompleted | ModelPrLandingGithubFailed,
) -> ModelGhopsRow:
    """``merged``, ``enqueued``, ``failed``, or ``deferred`` when nothing merged or queued."""
    if isinstance(result, ModelPrLandingGithubFailed):
        outcome = "failed"
    elif result.mode is not EnumPrLandingGithubMode.ENFORCE:
        outcome = "deferred"
    elif _sent_merge(result):
        outcome = "merged"
    elif result.operation is EnumPrLandingGithubOperation.ENQUEUE:
        outcome = "enqueued"
    else:
        outcome = "deferred"
    return ModelGhopsRow(kind="merge", outcome=outcome)


def repo_merged_event(
    result: ModelPrLandingGithubCompleted | ModelPrLandingGithubFailed,
    merged_at: datetime,
) -> ModelRepoMerged | None:
    """The event to publish, or None when this result made no merge or names no merge commit."""
    if (
        not isinstance(result, ModelPrLandingGithubCompleted)
        or not _sent_merge(result)
        or result.merge_sha is None
        or result.pr_state is None
    ):
        return None
    return ModelRepoMerged(
        repo=result.repository,
        base=result.pr_state.base_ref,
        merge_sha=result.merge_sha,
        pr_number=result.pr_number,
        merged_at=merged_at,
        source=MERGE_EVENT_SOURCE,
    )


__all__: list[str] = ["MERGE_EVENT_SOURCE", "merge_row", "repo_merged_event"]
