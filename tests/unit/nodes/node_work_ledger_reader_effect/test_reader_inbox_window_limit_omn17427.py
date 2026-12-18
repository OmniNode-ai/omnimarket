# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A moved inbox read names its window and limit; a moved open-claims read names its lane (OMN-17427).

The tick's inbox read wants the last 24 hours of one lane's inbox, and the lane identity check wants one lane's open
claim. Both were whole-open-set reads (5,784 inbox items in 28 to 46 s; every lane's claim for one lane's answer).
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from pydantic import ValidationError

from omnimarket.models.model_point_query import ModelPointQuery
from omnimarket.nodes.node_work_ledger_reader_effect.adapters import InMemoryEventSink
from omnimarket.nodes.node_work_ledger_reader_effect.handlers import (
    HandlerWorkLedgerReader,
)
from omnimarket.nodes.node_work_ledger_reader_effect.models import (
    EnumReaderQuery,
    EnumReaderStatus,
    ModelPointAnswer,
    ModelReaderRequest,
)
from tests.unit.nodes.node_work_ledger_query_effect.state_fixtures import (
    NOW,
    FakeStateReader,
    claim_entity,
    msg_entity,
)
from tests.unit.nodes.node_work_ledger_reader_effect.test_reader_chain_events import (
    QueryNodePointRead,
    overlay,
)

pytestmark = pytest.mark.unit


def read(entities: tuple[object, ...], **fields: object) -> tuple[object, object]:
    reader = QueryNodePointRead(FakeStateReader(entities))  # type: ignore[arg-type]
    result = HandlerWorkLedgerReader(
        overlay(moved_readers=("cutover-owner",)),
        reader,
        InMemoryEventSink(),
        clock=lambda: NOW,
    ).handle(ModelReaderRequest.model_validate({"reader": "cutover-owner", **fields}))
    return result, reader


def test_golden_chain_inbox_window_hours_sends_since_and_limit_one_page() -> None:
    result, reader = read(
        (msg_entity(),),
        query="inbox",
        lane="lane-x",
        window_hours=24,
        limit=100,
    )
    assert result.status is EnumReaderStatus.OK  # type: ignore[attr-defined]
    [sent] = reader.requests  # type: ignore[attr-defined]
    assert sent.since == NOW - timedelta(hours=24)
    assert sent.limit == 100
    assert sent.page_size == 100
    assert sent.lanes == ("lane-x",)


def test_golden_chain_open_claims_lane_is_sent_to_the_node() -> None:
    result, reader = read((claim_entity(),), query="open-claims", lane="lane-x")
    assert result.status is EnumReaderStatus.OK  # type: ignore[attr-defined]
    [sent] = reader.requests  # type: ignore[attr-defined]
    assert sent.lane == "lane-x"
    assert sent.lanes == ()


def test_error_chain_window_on_a_holds_read_and_limit_on_a_claims_read_are_refused() -> (
    None
):
    with pytest.raises(ValidationError, match="window_hours"):
        ModelReaderRequest(reader="h", query=EnumReaderQuery.HOLDS, window_hours=6)
    with pytest.raises(ValidationError, match="limit is only for an inbox read"):
        ModelReaderRequest(reader="h", query=EnumReaderQuery.OPEN_CLAIMS, limit=5)


def test_control_inbox_without_window_or_limit_sends_neither() -> None:
    _, reader = read((msg_entity(),), query="inbox", lane="lane-x")
    [sent] = reader.requests  # type: ignore[attr-defined]
    assert sent.since is None
    assert sent.limit is None


class CursorEverPointRead:
    """A query node that predates the limit: every page answers a cursor to the next."""

    def __init__(self) -> None:
        self.requests: list[ModelPointQuery] = []

    def read(self, query: ModelPointQuery) -> ModelPointAnswer:
        self.requests.append(query)
        return ModelPointAnswer(
            lines=(
                "inbox lane-x: 1 open, 1 need action (HOLD:0 ask:1), 0 FYI, newest=none",
            ),
            matched=1,
            watermark=NOW,
            next_cursor=f"c{len(self.requests)}",
        )


def test_error_chain_a_limited_read_is_one_page_even_when_the_node_answers_a_cursor() -> (
    None
):
    """A node that predates the limit pages on with a cursor; the reader reads one page, never the open set."""
    reader = CursorEverPointRead()
    result = HandlerWorkLedgerReader(
        overlay(moved_readers=("cutover-owner",)),
        reader,
        InMemoryEventSink(),
        clock=lambda: NOW,
    ).handle(
        ModelReaderRequest(
            reader="cutover-owner", query=EnumReaderQuery.INBOX, lane="lane-x", limit=50
        )
    )
    assert result.status is EnumReaderStatus.OK
    assert len(reader.requests) == 1
