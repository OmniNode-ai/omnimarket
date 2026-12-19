# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""An inbox point query names a since window and a limit; an open-claims read names one lane (OMN-17427).

Without a window the inbox of the session lane lists every open entry it was ever sent (5,784 items, 1.68 MB,
28 to 46 s over twelve pages); the tick wants the last 24 hours. The state query carries ``since``, a limit ends
the answer at one page of that size with no cursor, and the open-claims lane filter reaches the state query.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from omnimarket.models.work_ledger_query import EnumWorkLedgerQueryKind as K
from tests.unit.nodes.node_work_ledger_query_effect.state_fixtures import (
    NOW,
    FakeStateReader,
    claim_entity,
    msg_entity,
    node,
    request,
)

pytestmark = pytest.mark.unit

SINCE = NOW - timedelta(hours=24)


def test_golden_chain_inbox_since_reaches_the_state_query() -> None:
    reader = FakeStateReader((msg_entity(),))
    answer = node(reader).handle(
        request(K.INBOX, lane="lane-x", since=SINCE.isoformat())
    )
    assert answer.status == "ok"
    assert reader.queries[0].since == SINCE
    assert reader.queries[0].limit == 500


def test_golden_chain_inbox_limit_is_one_page_with_no_cursor() -> None:
    reader = FakeStateReader((msg_entity(),), has_more=True)
    answer = node(reader).handle(request(K.INBOX, lane="lane-x", limit=50))
    assert reader.queries[0].limit == 50
    assert answer.page_size == 50
    assert answer.next_cursor is None
    assert answer.lines[-1] == "  limit 50 reached: later open entries are not listed"


def test_golden_chain_open_claims_lane_reaches_the_state_query() -> None:
    reader = FakeStateReader((claim_entity(),))
    node(reader).handle(request(K.OPEN_CLAIMS, lane="lane-x"))
    assert reader.queries[0].lane == "lane-x"


def test_error_chain_since_on_an_open_claims_or_holds_read_is_refused() -> None:
    for kind in (K.OPEN_CLAIMS, K.HOLDS):
        with pytest.raises(ValidationError, match="since narrows"):
            request(kind, since=datetime(2026, 11, 1, tzinfo=UTC).isoformat())


def test_control_inbox_without_since_or_limit_pages_as_before() -> None:
    reader = FakeStateReader((msg_entity(),), has_more=True)
    answer = node(reader).handle(request(K.INBOX, lane="lane-x"))
    assert reader.queries[0].since is None
    assert reader.queries[0].limit == 500
    assert answer.next_cursor is not None
