# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Accepted-row events map to the old per-type row topics (plan L12, rollback path)."""

import pytest

from omnimarket.events.enum_ledger_row_type import EnumLedgerRowType
from omnimarket.events.model_ledger_row_event import (
    work_ledger_event_id,
    work_ledger_row_id,
)
from omnimarket.models.work_ledger_republish import (
    ModelWorkLedgerRepublishAcceptedRow,
    ModelWorkLedgerRepublishRequest,
)
from omnimarket.nodes.node_work_ledger_republish_compute import (
    HandlerWorkLedgerRepublish,
)

pytestmark = pytest.mark.unit

CLAIM = (
    "2026-12-07T09:00:00Z | CLAIM | lane=l1 | ticket=OMN-19609 | "
    "scope=x | est ~1 lane-hours; displaces y; (OMN-19609)"
)
HOLD = "2026-12-07T09:01:00Z | HOLD | lane=l1 | id=h1 | surface=s | text"


def _row(raw: str, **kw: object) -> ModelWorkLedgerRepublishAcceptedRow:
    return ModelWorkLedgerRepublishAcceptedRow(
        row_id=work_ledger_row_id(raw), raw_row=raw, source="onex-ledger", **kw
    )


def test_each_row_maps_to_its_own_old_topic_in_order() -> None:
    plan = HandlerWorkLedgerRepublish().handle(
        ModelWorkLedgerRepublishRequest(
            ledger_id="rolling-work-ledger",
            rows=(_row(CLAIM, ledger_seq=1), _row(HOLD, ledger_seq=2)),
        )
    )
    assert plan.refused == ()
    assert [c.topic for c in plan.commands] == [
        EnumLedgerRowType.CLAIM.topic,
        EnumLedgerRowType.HOLD.topic,
    ]
    first = plan.commands[0]
    assert first.payload["raw_row"] == CLAIM
    assert first.payload["ledger_seq"] == 1
    assert first.event_id == str(
        work_ledger_event_id("rolling-work-ledger", work_ledger_row_id(CLAIM))
    )


def test_replay_is_idempotent() -> None:
    request = ModelWorkLedgerRepublishRequest(
        ledger_id="rolling-work-ledger", rows=(_row(CLAIM, ledger_seq=1),)
    )
    handler = HandlerWorkLedgerRepublish()
    assert handler.handle(request) == handler.handle(request)


def test_unparseable_row_is_refused_not_published() -> None:
    bad = "not a ledger row"
    plan = HandlerWorkLedgerRepublish().handle(
        ModelWorkLedgerRepublishRequest(
            ledger_id="rolling-work-ledger",
            rows=(_row(bad), _row(CLAIM, ledger_seq=1)),
        )
    )
    assert [c.topic for c in plan.commands] == [EnumLedgerRowType.CLAIM.topic]
    assert [r.row_id for r in plan.refused] == [work_ledger_row_id(bad)]
