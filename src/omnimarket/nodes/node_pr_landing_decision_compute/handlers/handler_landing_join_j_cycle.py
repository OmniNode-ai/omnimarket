# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""J-cycle (piece 14 to piece 9): the landing decision consumes piece 14's signed review receipt (OMN-22973).

Canonical shape: ``handle(ModelJoinJCycleRequest) -> ModelJoinJCycleResult``. The handler answers piece 9 on the floor's
emission contract, under the correlation id piece 14's review chain carries:

* the head's receipt is missing, on another head, unsigned, blocked, or its rung record leaves a rung unnamed: a typed
  ``upstream_`` refusal that never started, and the decision names the same reason as the head's held reason;
* the receipt is signed and passed on the exact head: a start, the landing decision, then a success when the decision
  merges the head, or a typed ``not_merged`` failure with the start before it when the decision holds it for another
  reason.

Every rung of the review that gave no vote (unavailable or timed out) is named in the result with its cause, on a refusal
and on a merge alike: an absent rung is typed, never skipped silently. The decision is the node's own ``decide_landing``,
called as the landing controller calls it. Everything else is injected: the emission sink and the clock. Its settings are
the contract's ``join_j_cycle`` section.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from importlib import resources
from typing import Any, Literal

import yaml

from omnimarket.handlers.emission_sink import ProtocolEmissionSink
from omnimarket.models.floor_17a import ModelNodeEmission
from omnimarket.nodes.node_pr_landing_decision_compute.handlers.handler_pr_landing_decision import (
    decide_landing,
)
from omnimarket.nodes.node_pr_landing_decision_compute.models.enum_landing import (
    EnumLandingActionKind,
)
from omnimarket.nodes.node_pr_landing_decision_compute.models.model_landing_join_j_cycle import (
    EnumJoinJCycleOutcome,
    ModelJoinJCyclePolicy,
    ModelJoinJCycleRequest,
    ModelJoinJCycleResult,
)
from omnimarket.nodes.node_pr_landing_decision_compute.models.model_landing_review_receipt import (
    EnumReviewReceiptVerdict,
)
from omnimarket.nodes.node_pr_landing_decision_compute.review_receipt import (
    SKIP_FOR_REVIEW_VERDICT,
    read_review_receipt,
)

_NODE = "node_pr_landing_decision_compute"
_SECTION = "join_j_cycle"


def load_join_j_cycle_policy(
    contract: Mapping[str, Any] | None = None,
) -> ModelJoinJCyclePolicy:
    """The contract's ``join_j_cycle`` section; an absent section or key refuses naming it."""
    if contract is None:
        contract = yaml.safe_load(
            resources.files(f"omnimarket.nodes.{_NODE}")
            .joinpath("contract.yaml")
            .read_text()
        )
    section = contract.get(_SECTION) if contract else None
    if not isinstance(section, dict):
        raise ValueError(f"{_NODE} contract declares no {_SECTION} section")
    for key in ModelJoinJCyclePolicy.model_fields:
        if key not in section:
            raise ValueError(f"{_NODE} contract {_SECTION}.{key} is absent")
    return ModelJoinJCyclePolicy(**section)


class HandlerLandingJoinJCycle:
    def __init__(
        self,
        *,
        sink: ProtocolEmissionSink | None = None,
        policy: ModelJoinJCyclePolicy | None = None,
        clock: Callable[[], datetime] | None = None,
        backend: Literal["in_memory", "real"] = "real",
    ) -> None:
        self._sink = sink
        self._policy = policy if policy is not None else load_join_j_cycle_policy()
        self._clock = clock or (lambda: datetime.now(UTC))
        self._backend = backend

    @property
    def handler_type(self) -> Literal["NODE_HANDLER"]:
        return "NODE_HANDLER"

    @property
    def handler_category(self) -> Literal["EFFECT"]:
        return "EFFECT"

    def handle(self, request: ModelJoinJCycleRequest) -> ModelJoinJCycleResult:
        facts = request.facts
        pr = next((p for p in facts.prs if p.pr == request.pr), None)
        if pr is None:
            raise ValueError(f"{request.pr} is not in the facts")
        reading = read_review_receipt(pr)
        if reading is None:
            raise ValueError(f"{request.pr} carries no review_receipt fact to join on")
        cid = request.correlation_id
        policy = self._policy
        refusals = {
            EnumReviewReceiptVerdict.MISSING: (
                EnumJoinJCycleOutcome.HELD_MISSING,
                policy.missing_failure_code,
            ),
            EnumReviewReceiptVerdict.WRONG_HEAD: (
                EnumJoinJCycleOutcome.HELD_WRONG_HEAD,
                policy.wrong_head_failure_code,
            ),
            EnumReviewReceiptVerdict.UNSIGNED: (
                EnumJoinJCycleOutcome.HELD_UNSIGNED,
                policy.unsigned_failure_code,
            ),
            EnumReviewReceiptVerdict.BLOCKED: (
                EnumJoinJCycleOutcome.HELD_BLOCKED,
                policy.blocked_failure_code,
            ),
            EnumReviewReceiptVerdict.UNTYPED_RUNG: (
                EnumJoinJCycleOutcome.HELD_UNTYPED_RUNG,
                policy.untyped_rung_failure_code,
            ),
        }
        if reading.verdict in refusals:
            outcome, code = refusals[reading.verdict]
            self._emit(
                cid, "failure", failure_code=code, failure_detail=reading.detail[:300]
            )
            return ModelJoinJCycleResult(
                outcome=outcome,
                correlation_id=cid,
                failure_code=code,
                detail=reading.detail,
                skip_reason=SKIP_FOR_REVIEW_VERDICT[reading.verdict].value,
                absent_rungs=reading.absent_rungs,
            )

        self._emit(cid, "start")
        decision = decide_landing(facts)
        merged = any(
            a.kind is EnumLandingActionKind.MERGE
            and a.subject == request.pr
            and a.head_sha == pr.head_sha
            for a in decision.actions
        )
        if merged:
            self._emit(cid, "success", counters={"merges_decided": 1})
            return ModelJoinJCycleResult(
                outcome=EnumJoinJCycleOutcome.MERGEABLE,
                correlation_id=cid,
                detail=reading.detail,
                merge_head=pr.head_sha,
                absent_rungs=reading.absent_rungs,
            )
        skip = next(
            (s.reason.value for s in decision.land_skips if s.pr == request.pr), None
        )
        code = policy.not_merged_failure_code
        detail = f"the review receipt passed and the decision still held the head: {skip or 'not a landing candidate'}"
        self._emit(cid, "failure", failure_code=code, failure_detail=detail[:300])
        return ModelJoinJCycleResult(
            outcome=EnumJoinJCycleOutcome.HELD_OTHER,
            correlation_id=cid,
            failure_code=code,
            detail=detail,
            skip_reason=skip,
            absent_rungs=reading.absent_rungs,
        )

    def _emit(self, cid: str, phase: str, **extra: object) -> None:
        if self._sink is None:
            raise ValueError(
                "HandlerLandingJoinJCycle was built without an emission sink; inject one to emit"
            )
        self._sink.emit(
            ModelNodeEmission.model_validate(
                {
                    "node": self._policy.emission_node,
                    "piece": self._policy.to_piece,
                    "correlation_id": cid,
                    "phase": phase,
                    "emitted_at": self._clock(),
                    "backend": self._backend,
                    "drill": False,
                    **extra,
                }
            )
        )


__all__ = ["HandlerLandingJoinJCycle", "load_join_j_cycle_policy"]
