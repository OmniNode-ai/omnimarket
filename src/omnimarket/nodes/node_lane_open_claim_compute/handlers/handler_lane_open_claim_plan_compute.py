# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Handler of node_lane_open_claim_plan_compute."""

from __future__ import annotations

from omnimarket.enums.enum_lane_open_claim import (
    EnumLanePlanAction,
    EnumLanePrior,
    EnumLaneReason,
    EnumLaneSetting,
    EnumLaneStorage,
)
from omnimarket.models.model_lane_open_claim import (
    ModelLaneCheck,
    ModelLaneLedgerRow,
    ModelLaneOpenClaimPlanComputeRequest,
    ModelLaneOpenClaimPlanComputeResult,
    ModelLanePlan,
)


class HandlerLaneOpenClaimPlanCompute:
    """Handler of the node."""

    def handle(
        self,
        request: ModelLaneOpenClaimPlanComputeRequest,
    ) -> ModelLaneOpenClaimPlanComputeResult:
        plan_lane_checks_value = plan_lane_checks(
            rows=request.rows,
            setting=request.setting,
            storage=request.storage,
            prior=request.prior,
        )
        return ModelLaneOpenClaimPlanComputeResult(
            plan_lane_checks=plan_lane_checks_value,
        )


def plan_lane_checks(
    rows: tuple[ModelLaneLedgerRow, ...],
    setting: EnumLaneSetting,
    storage: EnumLaneStorage,
    prior: EnumLanePrior,
) -> ModelLanePlan:
    """Say what happens to one request before any lane history is read.

    rows: every row of the request, in request order. Each has row_id (its
    number), row_type (CLAIM, TERMINAL, MSG and so on), lane, stamp, run,
    actor, host and parent_ticket; a value the row does not carry is empty
    text. setting: what is known of the setting lane_open_claims: not-read
    (it has not been asked for), refuse, off, absent (read, and no value is
    stored) or unread (it could not be read). storage: database (one lock
    holds the shared history) or file (no such lock). prior: what the append
    step already answered for this request before this rule: none, refused
    or retry.

    A row is an asked claim when all of these hold: row_type is CLAIM; actor
    is "script:onex-remote-lane"; run, lane and host are not empty; the part
    of host before its first ":" is not "cloud"; parent_ticket is empty.

    Decide in this order, the first line that applies wins:
    1. prior refused: action refuse, reason prior-refusal.
    2. prior retry: action retry, reason prior-retry.
    3. no row of rows is an asked claim: action bypass, reason
       no-claim-asked.
    4. setting not-read: action read-setting, reason none.
    5. setting off or absent: action bypass, reason rule-off.
    6. setting unread: action bypass, reason setting-unread. An unreadable
       setting never refuses and never asks for a retry.
    7. storage file: action bypass, reason not-judged-here.
    8. otherwise: action check, reason none.

    checks is empty unless the action is check. Then it holds one entry for
    each asked claim, in request order: row_id, lane and asked_run (the run)
    of that row, and earlier_row_ids: the row_id of every row of the request
    that stands before it, in request order.

    stated_reason: the reason an accepted receipt states, or None. It is
    the same as reason when reason is setting-unread or not-judged-here.
    For every other decision it is None.
    """

    def is_asked_claim(row: ModelLaneLedgerRow) -> bool:
        return (
            row.row_type == "CLAIM"
            and row.actor == "script:onex-remote-lane"
            and row.run != ""
            and row.lane != ""
            and row.host != ""
            and row.host.split(":", 1)[0] != "cloud"
            and row.parent_ticket == ""
        )

    def make_plan(
        action: EnumLanePlanAction,
        reason: EnumLaneReason,
        checks: tuple[ModelLaneCheck, ...] = (),
    ) -> ModelLanePlan:
        stated_reason = (
            reason
            if reason in (EnumLaneReason.SETTING_UNREAD, EnumLaneReason.NOT_JUDGED_HERE)
            else None
        )
        return ModelLanePlan(
            action=action,
            reason=reason,
            checks=checks,
            stated_reason=stated_reason,
        )

    if prior == EnumLanePrior.REFUSED:
        return make_plan(EnumLanePlanAction.REFUSE, EnumLaneReason.PRIOR_REFUSAL)
    if prior == EnumLanePrior.RETRY:
        return make_plan(EnumLanePlanAction.RETRY, EnumLaneReason.PRIOR_RETRY)

    asked = [row for row in rows if is_asked_claim(row)]
    if not asked:
        return make_plan(EnumLanePlanAction.BYPASS, EnumLaneReason.NO_CLAIM_ASKED)
    if setting == EnumLaneSetting.NOT_READ:
        return make_plan(EnumLanePlanAction.READ_SETTING, EnumLaneReason.NONE)
    if setting in (EnumLaneSetting.OFF, EnumLaneSetting.ABSENT):
        return make_plan(EnumLanePlanAction.BYPASS, EnumLaneReason.RULE_OFF)
    if setting == EnumLaneSetting.UNREAD:
        return make_plan(EnumLanePlanAction.BYPASS, EnumLaneReason.SETTING_UNREAD)
    if storage == EnumLaneStorage.FILE:
        return make_plan(EnumLanePlanAction.BYPASS, EnumLaneReason.NOT_JUDGED_HERE)

    checks = tuple(
        ModelLaneCheck(
            row_id=row.row_id,
            lane=row.lane,
            asked_run=row.run,
            earlier_row_ids=tuple(r.row_id for r in rows[: rows.index(row)]),
        )
        for row in asked
    )
    return make_plan(EnumLanePlanAction.CHECK, EnumLaneReason.NONE, checks)
