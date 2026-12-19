# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Each inbox point line carries the cells the ledger-msg inbox reader prints (OMN-17427).

The ledger-msg inbox reader (inbox.sh) prints every open MSG and HOLD addressed to a lane or to ``all``,
and its readers take the row's stamp, its sender, its id and whether it carries a ``receipt`` cell. The
point lines printed the id, the sender and the free text, and listed only the entries that need action,
so a ``to=all`` message was counted as FYI and never shown. Each line now carries ``at=<stamp>`` and the
``receipt`` cell when the row has one, and an FYI entry has its own line, marked ``FYI``.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from omnimarket.models.work_ledger_query import (
    EnumWorkLedgerQueryKind as K,
)
from omnimarket.models.work_ledger_query import (
    ModelWorkLedgerStateEntity,
)
from tests.unit.nodes.node_work_ledger_query_effect.state_fixtures import (
    FakeStateReader,
    hold_entity,
    msg_entity,
    node,
    record,
    request,
)

pytestmark = pytest.mark.unit

RECEIPT_RAW = (
    "2026-11-01T12:00:00Z | MSG | from=lane-result-sweep | to=lane-x | id=msg-r "
    "| receipt=lane-y@2026-11-01T11:59:00Z | the lane ended partial"
)
ALL_RAW = (
    "2026-11-01T13:00:00Z | MSG | from=orch-1 | to=all | id=msg-all "
    "| ticket=OMN-2 | a ruling every lane reads"
)


def _entity(raw: str, key: str, scope_to: str, hour: int) -> ModelWorkLedgerStateEntity:
    return ModelWorkLedgerStateEntity(
        entity_key=f"msg:{key}",
        kind="msg",
        lane=raw.split("from=", 1)[1].split(" ", 1)[0],
        ticket=None,
        scope_to=scope_to,
        opened_at=datetime(2026, 11, 1, hour, tzinfo=UTC),
        opened_row=record(raw, f"row-{key}"),
    )


def test_golden_chain_each_action_line_carries_the_row_stamp() -> None:
    reader = FakeStateReader((hold_entity(), msg_entity()))
    result = node(reader).handle(request(K.INBOX, lanes=("lane-x",)))
    assert result.lines[1:] == (
        "  HOLD id=hold-a from=orch-1 at=2026-11-01T10:00:00Z db:row-hold-a: "
        "pause the surface",
        "  MSG id=msg-a from=orch-1 at=2026-11-01T11:00:00Z db:row-msg-a: "
        "please answer the question about the plan",
    )


def test_golden_chain_a_row_with_a_receipt_cell_prints_it() -> None:
    reader = FakeStateReader((_entity(RECEIPT_RAW, "msg-r", "lane-x", 12),))
    result = node(reader).handle(request(K.INBOX, lane="lane-x"))
    assert result.lines[1] == (
        "  MSG id=msg-r from=lane-result-sweep at=2026-11-01T12:00:00Z "
        "receipt=lane-y@2026-11-01T11:59:00Z db:row-msg-r: the lane ended partial"
    )


def test_golden_chain_a_message_to_all_is_listed_as_fyi() -> None:
    reader = FakeStateReader((msg_entity(), _entity(ALL_RAW, "msg-all", "all", 13)))
    result = node(reader).handle(request(K.INBOX, lane="lane-x"))
    assert result.lines == (
        "inbox lane-x: 2 open, 1 need action (HOLD:0 ask:1), 1 FYI, "
        "newest=2026-11-01T13:00:00Z",
        "  MSG id=msg-a from=orch-1 at=2026-11-01T11:00:00Z db:row-msg-a: "
        "please answer the question about the plan",
        "  FYI MSG id=msg-all from=orch-1 at=2026-11-01T13:00:00Z db:row-msg-all: "
        "a ruling every lane reads",
    )


def test_control_a_lane_with_nothing_open_prints_the_summary_only() -> None:
    reader = FakeStateReader(())
    result = node(reader).handle(request(K.INBOX, lane="lane-z"))
    assert result.lines == (
        "inbox lane-z: 0 open, 0 need action (HOLD:0 ask:0), 0 FYI, newest=none",
    )
