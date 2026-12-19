# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A moved reader asks the query node for catchup's window digest and pause_check's repo rows (OMN-27896).

``--query window-digest --window-hours N`` and ``--query repo-rows --repo R --window-hours N`` send one request of
that kind with the window's start, and print the node's lines; the node answers both on its point lane.
"""

from __future__ import annotations

import json
from datetime import timedelta

import pytest
from pydantic import ValidationError

from omnimarket.models.model_point_query import ModelPointQuery
from omnimarket.models.work_ledger_query import ModelWorkLedgerQueryRequest
from omnimarket.nodes.node_work_ledger_query_effect.handlers.handler_work_ledger_query import (
    HandlerWorkLedgerQuery,
)
from omnimarket.nodes.node_work_ledger_reader_effect.adapters import InMemoryEventSink
from omnimarket.nodes.node_work_ledger_reader_effect.adapters.point_read_adapters import (
    _request,
    answer_from_json,
)
from omnimarket.nodes.node_work_ledger_reader_effect.handlers import (
    HandlerWorkLedgerReader,
)
from omnimarket.nodes.node_work_ledger_reader_effect.models import (
    EnumReaderStatus,
    ModelPointAnswer,
    ModelReaderRequest,
)
from tests.unit.nodes.node_work_ledger_query_effect.test_window_point_queries_omn27896 import (
    NOW,
    ROWS,
    StoreReader,
)
from tests.unit.nodes.node_work_ledger_reader_effect.test_reader_chain_events import (
    overlay,
)

pytestmark = pytest.mark.unit


class StoreNodeRead:
    """The query node's handler over the store fake, reached through the reader's own wire request."""

    def __init__(self) -> None:
        self._node = HandlerWorkLedgerQuery(reader=StoreReader(ROWS), now=lambda: NOW)
        self.requests: list[ModelPointQuery] = []
        self.wire: list[dict[str, object]] = []

    def read(self, query: ModelPointQuery) -> ModelPointAnswer:
        self.requests.append(query)
        correlation = "4b8b2c55-5f1d-4f5e-9f53-5a8f0c9b7c11"
        wire = _request(query, correlation)
        self.wire.append(wire)
        result = self._node.handle(
            ModelWorkLedgerQueryRequest.model_validate({**wire, "now": NOW})
        )
        return answer_from_json(json.loads(result.model_dump_json()), correlation)


def _read(**fields: object) -> tuple[object, StoreNodeRead]:
    read = StoreNodeRead()
    result = HandlerWorkLedgerReader(
        overlay(moved_readers=("ledger-catchup", "pause-check")),
        read,
        InMemoryEventSink(),
        clock=lambda: NOW,
    ).handle(ModelReaderRequest.model_validate(fields))
    return result, read


def test_window_digest_sends_one_point_request_and_prints_the_digest() -> None:
    result, read = _read(
        reader="ledger-catchup", query="window-digest", window_hours=12, limit=4
    )
    assert result.status is EnumReaderStatus.OK  # type: ignore[attr-defined]
    [wire] = read.wire
    assert wire["query"] == "window-digest"
    assert wire["since"] == (NOW - timedelta(hours=12)).strftime("%Y-%m-%dT%H:%M:%SZ")
    assert wire["limit"] == 4
    lines = result.lines  # type: ignore[attr-defined]
    assert lines[0].startswith("Window: 2026-12-18T14:00:00Z -> ")
    assert "6. FRICTION rows: 1" in lines


def test_repo_rows_sends_the_repo_and_prints_the_rows() -> None:
    result, read = _read(
        reader="pause-check", query="repo-rows", repo="omnimarket", window_hours=12
    )
    assert result.status is EnumReaderStatus.OK  # type: ignore[attr-defined]
    [wire] = read.wire
    assert wire["query"] == "repo-rows"
    assert wire["repo"] == "omnimarket"
    assert result.lines == (  # type: ignore[attr-defined]
        ROWS[3].text,
        ROWS[5].text,
        ROWS[6].text,
        ROWS[7].text,
        ROWS[8].text,
        ROWS[15].text,
        ROWS[17].text,
    )


@pytest.mark.parametrize(
    "fields",
    [
        {"query": "repo-rows", "window_hours": 24},
        {"query": "rows", "window_hours": 24, "repo": "omnimarket"},
        {"query": "window-digest"},
        {"query": "window-digest", "window_hours": 24, "until": NOW},
    ],
)
def test_a_window_point_read_is_refused_when_it_is_not_named_fully(
    fields: dict[str, object],
) -> None:
    with pytest.raises(ValidationError):
        ModelReaderRequest.model_validate({"reader": "pause-check", **fields})
