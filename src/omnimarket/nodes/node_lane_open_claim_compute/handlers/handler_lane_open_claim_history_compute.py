# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Handler of node_lane_open_claim_history_compute."""

from __future__ import annotations

import itertools
from typing import cast

from omnimarket.enums.enum_lane_open_claim import (
    EnumLanePrepared,
    EnumLaneRead,
    EnumLaneRowKind,
)
from omnimarket.models.model_lane_open_claim import (
    ModelLaneAdmissionFacts,
    ModelLaneLedgerRow,
    ModelLaneOpenClaimHistoryComputeRequest,
    ModelLaneOpenClaimHistoryComputeResult,
    ModelLaneOrder,
    ModelLanePrepared,
    ModelLaneResolution,
    ModelLaneRow,
    ModelLaneStoredRow,
)


class HandlerLaneOpenClaimHistoryCompute:
    """Handler of the node."""

    def handle(
        self,
        request: ModelLaneOpenClaimHistoryComputeRequest,
    ) -> ModelLaneOpenClaimHistoryComputeResult:
        prepare_lane_history_value = prepare_lane_history(
            stored=request.stored,
            earlier=request.earlier,
            lane=request.lane,
            asked_run=request.asked_run,
            read=request.read,
            resolved=request.resolved,
        )
        return ModelLaneOpenClaimHistoryComputeResult(
            prepare_lane_history=prepare_lane_history_value,
        )


def prepare_lane_history(
    stored: tuple[ModelLaneStoredRow, ...],
    earlier: tuple[ModelLaneLedgerRow, ...],
    lane: str,
    asked_run: str,
    read: EnumLaneRead,
    resolved: tuple[ModelLaneResolution, ...],
) -> ModelLanePrepared:
    """Say in which orders the lane's rows may stand, and state the facts of each.

    stored: the rows the history read gave, in any sequence; each has fact
    (the stored text, ledger_seq or None, and db_time, the database time)
    and row (the values parsed from that text). earlier: the rows of the
    request that stand before the asked claim, in request order. row_id is
    unique over stored and earlier together. lane: the lane name asked.
    asked_run: the run of the asked claim. read: read (the history was
    read), failed (it could not be read) or unavailable (the database did
    not answer). resolved: for orders asked for before, which CLAIM each
    closing row closes in that order, as the existing resolver of the
    ledger says; empty on the first call.

    read unavailable: state unavailable. read failed: state unread. Both
    give no order and no admission.

    Otherwise the counting rows are the stored rows and the earlier rows
    whose lane equals lane and whose row_type is CLAIM or TERMINAL. Every
    other row, also one with an empty row_type (its text did not parse), is
    left out.

    An order lists the row_id of every counting row once. Stored rows
    without ledger_seq stand first, the earlier db_time first; then the
    stored rows with ledger_seq, the smaller first; then the earlier rows,
    as given. Stamps decide nothing. Stored rows without ledger_seq that
    have the same db_time are tied: among themselves they may stand in any
    order, and orders holds every possibility once, over all tied groups
    together. With no tie there is one order. With no counting row there is
    one order, and it is empty.

    state resolve: some order has no entry in resolved whose row_ids equal
    that order's. orders holds every order, admissions is empty.

    state ready: every order has its entry. orders holds every order and
    admissions holds one value for each, in the same sequence: asked_run;
    history_read true; rows, one for each counting row in that order:
    position 1, 2, 3 and so on; kind claim for a CLAIM row, closing for a
    TERMINAL row; the stamp and the run of the row; is_runner true when its
    actor is "script:onex-remote-lane"; is_child true when its
    parent_ticket is not empty; closed_position: on a closing row the
    position, in this order, of the CLAIM that the entry of this order
    names for it, or None when the entry names none or has no close for it;
    None on every CLAIM row.
    """
    if read == EnumLaneRead.UNAVAILABLE:
        return ModelLanePrepared(
            state=EnumLanePrepared.UNAVAILABLE,
            orders=(),
            admissions=(),
        )
    if read == EnumLaneRead.FAILED:
        return ModelLanePrepared(
            state=EnumLanePrepared.UNREAD,
            orders=(),
            admissions=(),
        )

    stored_counting = [
        item
        for item in stored
        if item.row.lane == lane and item.row.row_type in ("CLAIM", "TERMINAL")
    ]
    earlier_counting = [
        row
        for row in earlier
        if row.lane == lane and row.row_type in ("CLAIM", "TERMINAL")
    ]

    by_id: dict[int, ModelLaneLedgerRow] = {}
    for item in stored_counting:
        by_id[item.row.row_id] = item.row
    for row in earlier_counting:
        by_id[row.row_id] = row

    without_seq = sorted(
        (item for item in stored_counting if item.fact.ledger_seq is None),
        key=lambda item: item.fact.db_time,
    )
    with_seq = sorted(
        (item for item in stored_counting if item.fact.ledger_seq is not None),
        key=lambda item: cast(int, item.fact.ledger_seq),
    )

    tied_groups: list[list[ModelLaneStoredRow]] = []
    for item in without_seq:
        if tied_groups and tied_groups[-1][0].fact.db_time == item.fact.db_time:
            tied_groups[-1].append(item)
        else:
            tied_groups.append([item])

    group_permutations: list[list[tuple[int, ...]]] = []
    for group in tied_groups:
        if len(group) == 1:
            group_permutations.append([(group[0].row.row_id,)])
        else:
            group_permutations.append(
                list(itertools.permutations(item.row.row_id for item in group))
            )

    seq_ids = tuple(item.row.row_id for item in with_seq)
    earlier_ids = tuple(row.row_id for row in earlier_counting)

    if not group_permutations:
        order_id_tuples = [seq_ids + earlier_ids]
    else:
        order_id_tuples = [
            tuple(row_id for part in chain for row_id in part) + seq_ids + earlier_ids
            for chain in itertools.product(*group_permutations)
        ]

    orders = tuple(ModelLaneOrder(row_ids=row_ids) for row_ids in order_id_tuples)

    resolution_by_ids = {entry.row_ids: entry for entry in resolved}
    if any(row_ids not in resolution_by_ids for row_ids in order_id_tuples):
        return ModelLanePrepared(
            state=EnumLanePrepared.RESOLVE,
            orders=orders,
            admissions=(),
        )

    admissions: list[ModelLaneAdmissionFacts] = []
    for row_ids in order_id_tuples:
        position_by_id = {row_id: index + 1 for index, row_id in enumerate(row_ids)}
        entry = resolution_by_ids[row_ids]
        close_by_closing: dict[int, int | None] = {
            close.closing_row_id: close.claim_row_id for close in entry.closes
        }
        rows: list[ModelLaneRow] = []
        for index, row_id in enumerate(row_ids):
            ledger_row = by_id[row_id]
            if ledger_row.row_type == "CLAIM":
                kind = EnumLaneRowKind.CLAIM
                closed_position = None
            else:
                kind = EnumLaneRowKind.CLOSING
                claim_row_id = close_by_closing.get(row_id)
                closed_position = (
                    position_by_id.get(claim_row_id)
                    if claim_row_id is not None
                    else None
                )
            rows.append(
                ModelLaneRow(
                    position=index + 1,
                    kind=kind,
                    stamp=ledger_row.stamp,
                    run=ledger_row.run,
                    is_runner=ledger_row.actor == "script:onex-remote-lane",
                    is_child=ledger_row.parent_ticket != "",
                    closed_position=closed_position,
                )
            )
        admissions.append(
            ModelLaneAdmissionFacts(
                rows=tuple(rows),
                asked_run=asked_run,
                history_read=True,
            )
        )

    return ModelLanePrepared(
        state=EnumLanePrepared.READY,
        orders=orders,
        admissions=tuple(admissions),
    )
