# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""A ticket mention is no substitute for an open claim."""

from datetime import UTC, datetime
from uuid import UUID

import pytest

from omnimarket.models.work_ledger_query import (
    EnumWorkLedgerQueryKind,
    ModelWorkLedgerOpenClaim,
    ModelWorkLedgerQueryRequest,
    ModelWorkLedgerQueryResult,
    ModelWorkLedgerRowRecord,
)
from omnimarket.nodes.node_rsd_delivery_evidence_effect.handlers.handler_rsd_delivery_evidence import (
    claim_lanes,
    confirm_lane,
    matching_claims,
)

pytestmark = pytest.mark.unit
_NOW = datetime(2026, 12, 31, tzinfo=UTC)


def _claim(lane: str) -> ModelWorkLedgerOpenClaim:
    row = ModelWorkLedgerRowRecord(
        row_id=lane,
        row_ts=_NOW,
        row_type="CLAIM",
        row_lane=lane,
        text="claim",
        raw_row="claim",
        source="db",
    )
    return ModelWorkLedgerOpenClaim(
        lane=lane,
        claim=row,
        ticket="OMN-123",
        pr="project#9",
        newest_row_stamp=_NOW.isoformat(),
        newest_row_kind="CLAIM",
        rows=1,
        host="local",
        run="test",
        leases=(),
    )


def test_keep_both_exact_candidates_no_prefix_or_last_writer_wins() -> None:
    a, b = _claim("first"), _claim("second")
    other = a.model_copy(update={"ticket": "OMN-1234"})
    near = b.model_copy(update={"pr": "project#90"})
    assert claim_lanes([c.claim for c in (a, b, other, near)]) == ("first", "second")
    assert matching_claims(
        [a, b, other, near], repo="org/project", number=9, ticket="OMN-123"
    ) == (a, b)


def test_incomplete_point_answer_is_not_ownership() -> None:
    class Port:
        def handle(
            self, request: ModelWorkLedgerQueryRequest
        ) -> ModelWorkLedgerQueryResult:
            assert request.query == EnumWorkLedgerQueryKind.OPEN_CLAIMS
            assert request.lane == "first"
            return ModelWorkLedgerQueryResult(
                correlation_id=request.correlation_id,
                query=request.query,
                window_since=None,
                window_until=_NOW,
                matched=1,
                open_claims=(_claim("first"),),
                next_cursor="more",
            )

    with pytest.raises(ValueError, match="claim_read_incomplete"):
        confirm_lane(Port(), correlation_id=UUID(int=1), lane="first")
