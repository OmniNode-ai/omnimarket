# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The holds the landing controller applies before it merges, as one typed refusal.

``HandlerPrLandingMergeGate.handle(ModelLandingMergeGateRequest) -> ModelLandingMergeGateResult`` (definition-B).

In order, the first hold wins:

* a strict base this tick already merged into takes no second merge;
* a refusal kept under the same input key, for half an hour, is repeated without a new read;
* the head must be named by a proof line, unless it is exempt; an unread proof holds the merge;
* the criteria check's hold.

A proof or criteria refusal that was actually read is kept for later ticks; an unread one is not.
"""

from __future__ import annotations

from datetime import UTC, datetime
from importlib import resources
from typing import Final

import yaml

from omnimarket.nodes.node_pr_landing_merge_gate_compute.models.model_landing_merge_gate import (
    EnumLandingMergeRefusal,
    ModelLandingLabProof,
    ModelLandingMergeGateRequest,
    ModelLandingMergeGateResult,
    ModelLandingMergeMemo,
)

_LIMITS: Final[dict[str, int]] = yaml.safe_load(
    resources.files("omnimarket.nodes.node_pr_landing_merge_gate_compute")
    .joinpath("contract.yaml")
    .read_text(encoding="utf-8")
)["limits"]
_UNREAD_REFUSALS: Final[tuple[str, ...]] = (
    "needs-proof: the Lab line of",
    "criteria check not run",
    "CRITERIA_UNREADABLE",
)


def _when(stamp: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _memo_hit(request: ModelLandingMergeGateRequest) -> str:
    memo = request.memo
    if memo is None or not request.refusal_key or memo.key != request.refusal_key:
        return ""
    at, now = _when(memo.at), _when(request.now)
    if at is None or now is None:
        return ""
    if (now - at).total_seconds() > _LIMITS["refusal_memo_ttl_s"]:
        return ""
    unchanged = f"unchanged-since-tick-{memo.tick}"
    detail = memo.detail.strip()
    return f"{detail} [{unchanged}]" if detail else unchanged


def _lab_line_hold(subject: str, head: str, proof: ModelLandingLabProof) -> str:
    if proof.exempt:
        return ""
    if not proof.read:
        return (
            f"needs-proof: the Lab line of {subject} is unread just before the merge; "
            "the next tick reads it again"
        )
    named = proof.heads_named
    if any(len(cell) >= 7 and head.startswith(cell) for cell in named):
        return ""
    older = (
        f"; the Lab line names {', '.join(dict.fromkeys(c[:12] for c in named))}"
        if named
        else "; no Lab line names a head"
    )
    return (
        f"needs-proof: no Lab line of the author or the write node names head {head[:12]}{older}; "
        "the head needs a lab proof at it before it merges"
    )[: _LIMITS["refusal_detail_chars"]]


class HandlerPrLandingMergeGate:
    """Definition-B handler: no clock, no I/O."""

    def handle(
        self, request: ModelLandingMergeGateRequest
    ) -> ModelLandingMergeGateResult:
        def result(
            refusal: EnumLandingMergeRefusal | None = None, detail: str = ""
        ) -> ModelLandingMergeGateResult:
            remember = None
            if (
                refusal
                in (EnumLandingMergeRefusal.LAB_LINE, EnumLandingMergeRefusal.CRITERIA)
                and request.refusal_key
                and not detail.startswith(_UNREAD_REFUSALS)
            ):
                remember = ModelLandingMergeMemo(
                    key=request.refusal_key,
                    detail=detail[: _LIMITS["refusal_detail_chars"]],
                    at=request.now,
                    tick=request.tick,
                )
            return ModelLandingMergeGateResult(
                correlation_id=request.correlation_id,
                subject=request.subject,
                head_sha=request.head_sha,
                refusal=refusal,
                detail=detail,
                remember=remember,
            )

        if request.strict_base and request.strict_base in request.merged_bases:
            return result(
                EnumLandingMergeRefusal.STRICT_BASE,
                f"strict base {request.strict_base}: one merge per tick",
            )
        if hit := _memo_hit(request):
            return result(EnumLandingMergeRefusal.MEMOIZED, hit)
        if held := _lab_line_hold(request.subject, request.head_sha, request.lab_proof):
            return result(EnumLandingMergeRefusal.LAB_LINE, held)
        if request.criteria_hold:
            return result(EnumLandingMergeRefusal.CRITERIA, request.criteria_hold)
        return result()
