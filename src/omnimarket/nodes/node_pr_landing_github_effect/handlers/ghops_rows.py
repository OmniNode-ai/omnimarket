# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The decision-log rows of the landing controller's post-decision GitHub writes (OMN-27675).

The controller writes one row per action: its kind, and an outcome word. This module folds the
typed results of the effect's operations, and the class plan's deferred actions, into the same
two cells, so the shadow tick compares them with the controller's rows of the same tick.

Outcome words, from the controller's ``close_superseded``, ``superseded_close``, ``class_actions``
and ``escalation_actions``: ``closed`` (``already_closed`` when the PR was no longer open),
``commented``, ``retargeted``, ``rerun``, ``partial`` (a stale-summary rerun over several jobs
where some, not all, failed), ``failed`` and ``deferred`` (the quota cap left the action for the
next tick).

The ``merge`` row (OMN-27676) is read by ``merge_row`` from one arm or enqueue result:
``merged`` when ``mergePullRequest`` was sent, ``enqueued`` when the enqueue mutation was sent,
``deferred`` when the effect held the write back or sent no merge, else ``failed``.
"""

from __future__ import annotations

from collections.abc import Sequence

from pydantic import BaseModel, ConfigDict

from omnimarket.github_landing.github_landing_requests import (
    ENQUEUE_AT_HEAD_MUTATION,
    MERGE_AT_HEAD_MUTATION,
)
from omnimarket.models.model_landing_class_plan import (
    CLASS_KIND,
    ModelLandingClassPlanResult,
)
from omnimarket.nodes.node_pr_landing_github_effect.models import (
    EnumPrLandingGithubFailureReason,
    EnumPrLandingGithubMode,
    ModelPrLandingGithubCompleted,
    ModelPrLandingGithubFailed,
)

_OK_OUTCOME: dict[str, str] = {
    "close_superseded": "closed",
    "companion_close": "closed",
    "escalation_author_notified": "commented",
    "retarget_ask": "commented",
    "retarget": "retargeted",
    "stale_rerun": "rerun",
    "stale_copy_rerun": "rerun",
    "cancelled_rerun": "rerun",
}


# The effect's refusals that hold a merge back for a later tick, before any mutation.
_MERGE_HELD: frozenset[EnumPrLandingGithubFailureReason] = frozenset(
    {
        EnumPrLandingGithubFailureReason.GATE_WITHHELD,
        EnumPrLandingGithubFailureReason.HELD,
        EnumPrLandingGithubFailureReason.DRAFT,
        EnumPrLandingGithubFailureReason.QUOTA_FLOOR,
    }
)


class ModelGhopsRow(BaseModel):
    """One controller decision-log row's kind and outcome."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: str
    outcome: str


def ghops_row(
    kind: str,
    results: Sequence[ModelPrLandingGithubCompleted | ModelPrLandingGithubFailed],
) -> ModelGhopsRow:
    """The row the controller writes for ``kind`` when the effect returned ``results``.

    One result per effect command the action sent (a stale-summary refresh sends one per job).
    """
    if kind not in _OK_OUTCOME:
        raise ValueError(f"{kind} is not a post-decision GitHub write")
    if not results:
        raise ValueError("a performed action has at least one result")
    failed = [r for r in results if isinstance(r, ModelPrLandingGithubFailed)]
    if not failed:
        return ModelGhopsRow(kind=kind, outcome=_OK_OUTCOME[kind])
    if len(failed) < len(results):
        return ModelGhopsRow(kind=kind, outcome="partial")
    if (
        kind in ("close_superseded", "companion_close")
        and failed[0].reason is EnumPrLandingGithubFailureReason.PR_NOT_OPEN
    ):
        return ModelGhopsRow(kind=kind, outcome="already_closed")
    return ModelGhopsRow(kind=kind, outcome="failed")


def merge_row(
    result: ModelPrLandingGithubCompleted | ModelPrLandingGithubFailed,
) -> ModelGhopsRow:
    """The controller's ``merge`` row for one arm or enqueue result.

    A dry_run result records requests and sends none, so it never reads as a merge.
    """
    if isinstance(result, ModelPrLandingGithubFailed):
        outcome = "deferred" if result.reason in _MERGE_HELD else "failed"
        return ModelGhopsRow(kind="merge", outcome=outcome)
    sent: set[object] = set()
    if result.mode is EnumPrLandingGithubMode.ENFORCE:
        sent = {(r.body or {}).get("query") for r in result.requests}
    if MERGE_AT_HEAD_MUTATION in sent:
        outcome = "merged"
    elif ENQUEUE_AT_HEAD_MUTATION in sent:
        outcome = "enqueued"
    else:
        outcome = "deferred"
    return ModelGhopsRow(kind="merge", outcome=outcome)


def deferred_rows(plan: ModelLandingClassPlanResult) -> list[ModelGhopsRow]:
    """One ``deferred`` row for each class action the quota cap left for the next tick."""
    return [
        ModelGhopsRow(kind=CLASS_KIND[a.step], outcome="deferred")
        for a in plan.deferred
    ]


__all__: list[str] = ["ModelGhopsRow", "deferred_rows", "ghops_row", "merge_row"]
