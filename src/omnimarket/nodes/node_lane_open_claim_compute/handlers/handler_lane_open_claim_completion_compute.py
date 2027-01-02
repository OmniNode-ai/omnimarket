# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Handler of node_lane_open_claim_completion_compute."""

from __future__ import annotations

from omnimarket.enums.enum_lane_open_claim import (
    EnumLaneAction,
    EnumLaneAdmission,
    EnumLanePrepared,
    EnumLaneReason,
)
from omnimarket.models.model_lane_open_claim import (
    ModelLaneCheckOutcome,
    ModelLaneCompletion,
    ModelLaneLedgerRow,
    ModelLaneOpenClaimCompletionComputeRequest,
    ModelLaneOpenClaimCompletionComputeResult,
)


class HandlerLaneOpenClaimCompletionCompute:
    """Handler of the node."""

    def handle(
        self,
        request: ModelLaneOpenClaimCompletionComputeRequest,
    ) -> ModelLaneOpenClaimCompletionComputeResult:
        complete_lane_admission_value = complete_lane_admission(
            planned=request.planned,
            outcomes=request.outcomes,
            rows=request.rows,
        )
        return ModelLaneOpenClaimCompletionComputeResult(
            complete_lane_admission=complete_lane_admission_value,
        )


def complete_lane_admission(
    planned: int,
    outcomes: tuple[ModelLaneCheckOutcome, ...],
    rows: tuple[ModelLaneLedgerRow, ...],
) -> ModelLaneCompletion:
    """Say what the append step does with the answers it has so far.

    planned: how many checks the plan listed. outcomes: one entry for each
    check read so far, in the plan's order: lane, asked_run, state (what
    the history preparation ended with), orders, and answers (the admission
    answer for each order, in the same sequence; empty unless state is
    ready). rows: the ledger rows, stored and of the request, that the
    orders name.

    Walk outcomes in order. The first entry that does not pass decides and
    later entries are not looked at.
    - state unavailable: action retry, reason store-unavailable.
    - state unread or resolve, or state ready with no answer: action refuse,
      reason history-unread.
    - state ready and every answer refuses: action refuse, reason
      open-claim.
    - state ready and some answers refuse while others accept: the answer
      depends on an order that is not known: action refuse, reason
      history-unread.
    - state ready and every answer accepts: the entry passes.
    When every entry passes: action read-next when there are fewer entries
    than planned, else accept; reason none.

    lane: the lane of the deciding entry; empty for read-next and accept.
    claims: for reason open-claim, the rows of the CLAIMs that are
    outstanding under every order. For order i the outstanding CLAIMs are
    orders[i].row_ids[p - 1] for each p of answers[i].outstanding_positions;
    keep the row ids present for every order, listed as the first order
    lists them, each with its row from rows. Empty for every other reason.
    A CLAIM outstanding under some orders only is not named, so no host or
    time is stated that is not proven.
    open_count: for reason open-claim the smallest number of outstanding
    CLAIMs over the orders, else 0.
    """
    for outcome in outcomes:
        if outcome.state == EnumLanePrepared.UNAVAILABLE:
            return ModelLaneCompletion(
                action=EnumLaneAction.RETRY,
                reason=EnumLaneReason.STORE_UNAVAILABLE,
                lane=outcome.lane,
                open_count=0,
                claims=(),
            )
        if outcome.state in (EnumLanePrepared.UNREAD, EnumLanePrepared.RESOLVE):
            return ModelLaneCompletion(
                action=EnumLaneAction.REFUSE,
                reason=EnumLaneReason.HISTORY_UNREAD,
                lane=outcome.lane,
                open_count=0,
                claims=(),
            )
        if not outcome.answers:
            return ModelLaneCompletion(
                action=EnumLaneAction.REFUSE,
                reason=EnumLaneReason.HISTORY_UNREAD,
                lane=outcome.lane,
                open_count=0,
                claims=(),
            )
        verdicts = [answer.verdict for answer in outcome.answers]
        if all(verdict == EnumLaneAdmission.REFUSE for verdict in verdicts):
            per_order: list[list[int]] = []
            for order, answer in zip(outcome.orders, outcome.answers, strict=True):
                per_order.append(
                    [order.row_ids[p - 1] for p in answer.outstanding_positions]
                )
            if per_order:
                common = [
                    row_id
                    for row_id in per_order[0]
                    if all(row_id in other for other in per_order[1:])
                ]
                open_count = min(
                    len(answer.outstanding_positions) for answer in outcome.answers
                )
            else:
                common = []
                open_count = 0
            by_id: dict[int, ModelLaneLedgerRow] = {}
            for row in rows:
                by_id.setdefault(row.row_id, row)
            claims = tuple(by_id[row_id] for row_id in common if row_id in by_id)
            return ModelLaneCompletion(
                action=EnumLaneAction.REFUSE,
                reason=EnumLaneReason.OPEN_CLAIM,
                lane=outcome.lane,
                open_count=open_count,
                claims=claims,
            )
        if any(verdict == EnumLaneAdmission.REFUSE for verdict in verdicts):
            return ModelLaneCompletion(
                action=EnumLaneAction.REFUSE,
                reason=EnumLaneReason.HISTORY_UNREAD,
                lane=outcome.lane,
                open_count=0,
                claims=(),
            )

    if len(outcomes) < planned:
        return ModelLaneCompletion(
            action=EnumLaneAction.READ_NEXT,
            reason=EnumLaneReason.NONE,
            lane="",
            open_count=0,
            claims=(),
        )
    return ModelLaneCompletion(
        action=EnumLaneAction.ACCEPT,
        reason=EnumLaneReason.NONE,
        lane="",
        open_count=0,
        claims=(),
    )
