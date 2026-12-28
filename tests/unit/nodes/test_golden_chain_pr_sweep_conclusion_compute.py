# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Golden chain of the sweep conclusion node: typed request in, typed result out."""

from omnimarket.models.model_pr_sweep_conclusion import (
    EnumPrMergeAction,
    EnumPrNotConfirmedReason,
    ModelPrChangeRef,
    ModelPrMergedRead,
    ModelPrMergeOutcome,
    ModelPrSweepConclusionRequest,
)
from omnimarket.nodes.node_pr_sweep_conclusion_compute import (
    NodePrSweepConclusionCompute,
)


def test_only_a_read_that_says_merged_confirms_the_change() -> None:
    changes = tuple(
        ModelPrChangeRef(repo="org/repo", pr_number=number) for number in (1, 2)
    )
    result = NodePrSweepConclusionCompute().handle(
        ModelPrSweepConclusionRequest(
            candidates=changes,
            outcomes=tuple(
                ModelPrMergeOutcome(
                    repo=change.repo,
                    pr_number=change.pr_number,
                    target_branch="main",
                    action=EnumPrMergeAction.ENQUEUED,
                    node_id=f"node-{change.pr_number}",
                )
                for change in changes
            ),
            reads=(
                ModelPrMergedRead(
                    node_id="node-1",
                    repo="org/repo",
                    pr_number=1,
                    target_branch="main",
                    state="MERGED",
                    merged_at="2026-01-01T00:00:00Z",
                ),
            ),
            is_preview=False,
        )
    )
    confirmed = [c.pr_number for c in result.conclusions if c.confirmed]
    unread = [
        c.pr_number
        for c in result.conclusions
        if c.reason is EnumPrNotConfirmedReason.UNREAD
    ]
    assert (confirmed, unread) == ([1], [2])
