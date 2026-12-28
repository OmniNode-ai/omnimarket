# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A command's ledger query over the query node's maximum window is read in parts (OMN-26609).

Every read goes through the real query handler over an in-memory ledger, with the request and the
answer in their wire form, so the node's own window refusal and paging are what the handler meets.
"""

from __future__ import annotations

import asyncio
import contextlib
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
import yaml
from omnibase_core.models.container.model_onex_container import ModelONEXContainer
from pydantic import JsonValue

from omnimarket.handlers.work_ledger_query_topics import work_ledger_query_max_window
from omnimarket.models.work_ledger_query import (
    ModelWorkLedgerQueryRequest,
    ModelWorkLedgerQueryResult,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.handler_work_ledger_query import (
    HandlerWorkLedgerQuery,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.work_ledger_query_inmemory import (
    InMemoryWorkLedgerQueryReader,
)
from omnimarket.nodes.node_work_ledger_reader_effect.handlers.handler_work_ledger_query_parts import (
    HandlerWorkLedgerQueryParts,
    WorkLedgerPartUnreadError,
)
from omnimarket.nodes.node_work_ledger_reader_effect.models.model_query_parts_bindings import (
    ModelQueryPartsBindings,
)
from tests.unit.nodes.node_work_ledger_query_effect.state_fixtures import NOW

pytestmark = pytest.mark.unit

LONGEST = work_ledger_query_max_window()
DECLARED = yaml.safe_load(
    (
        Path(__file__).resolve().parents[4]
        / "src/omnimarket/nodes/node_work_ledger_reader_effect/contract.yaml"
    ).read_text(encoding="utf-8")
)["query_parts"]

# Rows across 90 days: one on each cut between the parts of a 90 day read, and three in one part.
AGES = (
    timedelta(days=89),
    timedelta(days=90) - LONGEST,
    timedelta(days=90) - LONGEST * 2,
    timedelta(days=20),
    timedelta(days=19),
    timedelta(days=18),
    timedelta(hours=1),
)


class Node:
    """The command's client over the real query handler; like it, raises on an error answer."""

    def __init__(self, fail_at: int | None = None) -> None:
        ledger = InMemoryWorkLedgerQueryReader(now=lambda: NOW - timedelta(minutes=1))
        for index, age in enumerate(AGES):
            stamp = f"{NOW - age:%Y-%m-%dT%H:%M:%SZ}"
            line = f"{stamp} | CLAIM | lane=lane-{index} | ticket=OMN-1"
            ledger.ingest({"row_id": f"row-{index}", "raw_row": line})
        self._node = HandlerWorkLedgerQuery(reader=ledger, now=lambda: NOW)
        self._fail_at = fail_at
        self.requests: list[ModelWorkLedgerQueryRequest] = []

    async def query(
        self, request: dict[str, JsonValue], *, timeout_s: float = 30.0
    ) -> dict[str, JsonValue]:
        sent = ModelWorkLedgerQueryRequest.model_validate(
            {"correlation_id": str(uuid4()), **request}
        )
        self.requests.append(sent)
        if len(self.requests) == self._fail_at:
            raise TimeoutError
        answer = self._node.handle(sent)
        if answer.error:
            raise RuntimeError("Ledger node reported a database error")
        return answer.model_dump(mode="json")


def _ask(
    node: Node, *, page_size: int | None = None, **fields: object
) -> ModelWorkLedgerQueryResult:
    bindings = ModelQueryPartsBindings(
        client=node,
        clock=lambda: NOW,
        page_size=page_size or DECLARED["page_size"],
        max_pages=DECLARED["max_pages"],
        read_timeout_seconds=DECLARED["read_timeout_seconds"],
    )
    container = MagicMock(spec=ModelONEXContainer)
    container.get_service.return_value = bindings
    handler = HandlerWorkLedgerQueryParts(container)
    request = ModelWorkLedgerQueryRequest.model_validate(
        {"correlation_id": str(uuid4()), "query": "rows", **fields}
    )
    return asyncio.run(handler.handle(request))


def _since(age: timedelta) -> datetime:
    return NOW - age


def _ids(result: ModelWorkLedgerQueryResult) -> list[str]:
    return [row.row_id for row in result.rows]


@pytest.mark.parametrize("page_size", [None, 1])
def test_a_long_window_returns_every_row_once_in_order(page_size: int | None) -> None:
    node = Node()
    result = _ask(node, page_size=page_size, since=_since(timedelta(days=90)))

    assert _ids(result) == [f"row-{index}" for index in range(len(AGES))]
    assert result.matched == len(AGES)
    assert result.next_cursor is None
    assert result.truncated is False
    assert all(q.until - q.since <= LONGEST for q in node.requests)


def test_a_window_that_ends_in_the_past_returns_the_rows_up_to_its_end() -> None:
    result = _ask(
        Node(), since=_since(timedelta(days=90)), until=_since(timedelta(days=19))
    )

    assert _ids(result) == [f"row-{index}" for index in range(5)]


def test_a_part_that_is_not_read_answers_unreadable() -> None:
    with pytest.raises(WorkLedgerPartUnreadError, match="unreadable"):
        _ask(Node(fail_at=2), since=_since(timedelta(days=90)))


def test_a_limit_answers_the_newest_rows_across_parts() -> None:
    node = Node()
    result = _ask(node, since=_since(timedelta(days=90)), limit=6)

    assert _ids(result) == [f"row-{index}" for index in range(1, len(AGES))]
    assert result.truncated is True
    assert len(node.requests) == 2


@pytest.mark.parametrize(
    "fields",
    [
        {"since": NOW - timedelta(days=20)},
        {"query": "holds"},
    ],
)
def test_a_query_that_fits_one_read_is_sent_once_unchanged(
    fields: dict[str, object],
) -> None:
    node = Node()
    # The in-memory ledger holds no state table, so the point query answers an error.
    with contextlib.suppress(RuntimeError):
        _ask(node, **fields)

    assert len(node.requests) == 1
    assert node.requests[0].page_size is None
    assert node.requests[0].until is None
