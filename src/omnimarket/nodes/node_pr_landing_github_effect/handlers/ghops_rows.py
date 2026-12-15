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
"""

from __future__ import annotations

from collections.abc import Sequence

from pydantic import BaseModel, ConfigDict

from omnimarket.nodes.node_pr_landing_class_plan_compute.handlers.handler_pr_landing_class_plan import (
    CLASS_KIND,
)
from omnimarket.nodes.node_pr_landing_class_plan_compute.models.model_landing_class_plan import (
    ModelLandingClassPlanResult,
)
from omnimarket.nodes.node_pr_landing_github_effect.models import (
    EnumPrLandingGithubFailureReason,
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


def deferred_rows(plan: ModelLandingClassPlanResult) -> list[ModelGhopsRow]:
    """One ``deferred`` row for each class action the quota cap left for the next tick."""
    return [
        ModelGhopsRow(kind=CLASS_KIND[a.step], outcome="deferred")
        for a in plan.deferred
    ]


__all__: list[str] = ["ModelGhopsRow", "deferred_rows", "ghops_row"]
