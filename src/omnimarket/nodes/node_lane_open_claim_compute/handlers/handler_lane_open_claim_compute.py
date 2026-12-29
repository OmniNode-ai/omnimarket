# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Handler of node_lane_open_claim_compute."""

from __future__ import annotations

from omnimarket.enums.enum_lane_open_claim import (
    EnumLaneAdmission,
    EnumLaneRowKind,
)
from omnimarket.models.model_lane_open_claim import (
    ModelLaneAdmissionFacts,
    ModelLaneAdmissionResult,
    ModelLaneOpenClaimComputeRequest,
    ModelLaneOpenClaimComputeResult,
    ModelLaneRow,
)


class HandlerLaneOpenClaimCompute:
    """Handler of the node."""

    def handle(
        self,
        request: ModelLaneOpenClaimComputeRequest,
    ) -> ModelLaneOpenClaimComputeResult:
        admit_value = admit(
            facts=request.facts,
        )
        return ModelLaneOpenClaimComputeResult(
            admit=admit_value,
        )


def admit(
    facts: ModelLaneAdmissionFacts,
) -> ModelLaneAdmissionResult:
    """Say whether a new CLAIM of one lane name may be written.

    The facts of one request. rows: every CLAIM row and closing row of the
    lane name that is stored, in the store's order, child CLAIMs included.
    Each row has position, its place in that order (a later row has a greater
    position); kind, CLAIM or CLOSING; stamp, the time text its writer put
    on it; run, the run id it carries, or empty when it carries none;
    is_runner, true for a row the lane runner wrote; is_child, true for a
    CLAIM a lane wrote for a child ticket; closed_position, on a closing row
    the position of the CLAIM it closes as the existing resolver of the
    ledger says, or None when it closes none (None on every CLAIM row).
    asked_run: the run id of the CLAIM now asked for. history_read: false
    when the rows could not be read.

    Outstanding CLAIMs. Only a row with kind CLAIM, is_runner true and
    is_child false can be outstanding. Such a CLAIM is closed only by a row
    that meets all of: kind CLOSING; its position greater than the CLAIM's
    position; its closed_position equal to the CLAIM's position; and its run
    either empty or equal to the CLAIM's run. Every other such CLAIM is
    outstanding. One closing row closes at most the one CLAIM at
    closed_position, also when two CLAIMs carry the same stamp. Stamps
    decide nothing: not the order, not which CLAIM is closed, not age.
    is_runner and is_child of a closing row decide nothing.

    verdict is ACCEPT exactly when history_read is true and no CLAIM is
    outstanding. Otherwise it is REFUSE. An outstanding CLAIM of asked_run
    itself is a REFUSE as well: asking again gives no right to start.

    outstanding_runs lists the run of each outstanding CLAIM, one entry per
    CLAIM, in order of position, the earliest first. outstanding_positions
    lists the position of each of those CLAIMs, in the same order. When
    history_read is false both are empty.
    """
    if not facts.history_read:
        return ModelLaneAdmissionResult(
            verdict=EnumLaneAdmission.REFUSE,
            outstanding_runs=(),
            outstanding_positions=(),
        )

    closing_rows = [row for row in facts.rows if row.kind == EnumLaneRowKind.CLOSING]

    outstanding: list[ModelLaneRow] = []
    for row in facts.rows:
        if row.kind != EnumLaneRowKind.CLAIM or not row.is_runner or row.is_child:
            continue
        closed = any(
            closing.position > row.position
            and closing.closed_position == row.position
            and (closing.run == "" or closing.run == row.run)
            for closing in closing_rows
        )
        if not closed:
            outstanding.append(row)

    outstanding.sort(key=lambda row: row.position)

    return ModelLaneAdmissionResult(
        verdict=(
            EnumLaneAdmission.ACCEPT if not outstanding else EnumLaneAdmission.REFUSE
        ),
        outstanding_runs=tuple(row.run for row in outstanding),
        outstanding_positions=tuple(row.position for row in outstanding),
    )
