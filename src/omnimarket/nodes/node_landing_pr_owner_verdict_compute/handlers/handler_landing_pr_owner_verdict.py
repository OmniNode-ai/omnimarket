# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Landing PR owner verdict (OMN-27767): one tick to one owner cell and one action cell per PR.

Pure: reads no file, runs no process, has no clock (the caller supplies ``now``). A tick older than the
limit is refused and its age named; nothing is read from it.
"""

from __future__ import annotations

from datetime import UTC, datetime

from omnimarket.nodes.node_landing_pr_owner_verdict_compute.models.model_landing_pr_owner_verdict import (
    ModelLandingPrOwnerVerdictRequest,
    ModelLandingPrOwnerVerdictResult,
    ModelLandingPrOwnerVerdictRow,
)

_STAMP = "%Y-%m-%dT%H:%M:%SZ"
CONTROLLER_REASONS = frozenset(
    {"worker_running", "pending_ci", "queued", "ready", "armed", "await_arm"}
)
PUSH_REASONS = frozenset({"head_cap", "no_result_file", "escalation_exhausted"})
EXTERNAL_PREFIX = "external:"
NO_OWNER = "no live owner"
CONTROLLER = "controller"
GOAL_LIST = "goal list"
DEFERRED = "deferred by class budget"
NEEDS_PUSH = "needs a push"


def _at(stamp: str) -> datetime:
    return datetime.strptime(stamp, _STAMP).replace(tzinfo=UTC)


def _word(word: str | None, gate: str | None) -> str | None:
    """The bare reason inside the controller's tick word (``gated:worker_gate:head_cap``, ``worker_running:queue_rejected``)."""
    if word and word.startswith("worker_running"):
        return "worker_running"
    if gate:
        return gate
    if not word:
        return word
    if word.startswith("gated:goal_paused"):
        return "goal_paused"
    if word.startswith("gated:worker_gate:"):
        return word[len("gated:worker_gate:") :]
    return word


def _cells(reason: str | None) -> tuple[str, str]:
    if reason is None:
        return NO_OWNER, "unread: the tick holds no reason"
    if reason in CONTROLLER_REASONS:
        return CONTROLLER, reason
    if reason in PUSH_REASONS:
        return NO_OWNER, NEEDS_PUSH
    if reason.startswith(EXTERNAL_PREFIX):
        return "external", f"wait for {reason[len(EXTERNAL_PREFIX) :]}"
    if reason == "goal_paused":
        return GOAL_LIST, GOAL_LIST
    return NO_OWNER, f"unread: reason {reason} is not mapped"


class HandlerLandingPrOwnerVerdict:
    """Maps one controller tick to the owner and action cells of each PR."""

    def handle(
        self, request: ModelLandingPrOwnerVerdictRequest
    ) -> ModelLandingPrOwnerVerdictResult:
        age = int((_at(request.now) - _at(request.tick_at)).total_seconds())
        if age > request.max_age_seconds or age < 0:
            return ModelLandingPrOwnerVerdictResult(
                status="stale",
                age_seconds=age,
                refusal=(
                    f"tick {request.tick_at} is {age} seconds old at {request.now}; "
                    f"a verdict reads a tick at most {request.max_age_seconds} seconds old"
                ),
            )
        newest = request.controller_tick_at
        if newest is not None and _at(request.tick_at) < _at(newest):
            return ModelLandingPrOwnerVerdictResult(
                status="stale",
                age_seconds=age,
                refusal=(
                    f"tick {request.tick_at} is older than the controller host's newest tick {newest}; "
                    "this copy of ticks.jsonl is behind"
                ),
            )
        deferred = set(request.deferred)
        prs = request.prs or sorted(request.pr_reasons)
        rows: list[ModelLandingPrOwnerVerdictRow] = []
        for pr in prs:
            word = request.pr_reasons.get(pr)
            reason = _word(word, request.worker_gated.get(pr))
            owner, action = _cells(reason)
            detail = ""
            if pr in deferred:
                owner, action = CONTROLLER, DEFERRED
            if reason == "worker_running":
                lease = request.leases.get(pr)
                detail = (
                    f"lease {lease}" if lease else "no lease in the tick's lease table"
                )
            gate = request.worker_gated.get(pr)
            if gate:
                detail = f"{detail}; gate {gate}".lstrip("; ")
            rows.append(
                ModelLandingPrOwnerVerdictRow(
                    pr=pr,
                    reason=word or "",
                    owner=owner,
                    action=action,
                    detail=detail,
                )
            )
        return ModelLandingPrOwnerVerdictResult(
            status="read", age_seconds=age, rows=rows
        )


__all__ = ["HandlerLandingPrOwnerVerdict"]
