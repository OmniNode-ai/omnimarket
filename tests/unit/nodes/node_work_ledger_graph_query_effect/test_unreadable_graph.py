# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-25483 AC2: malformed graph input answers a typed error, never an empty answer.

Each structural corruption is sealed: the test recomputes the canonical content
hash over the corrupted graph itself, so the hash check passes and only
structural validation can refuse the graph. Every probe goes through the public
handle_async, and a valid graph control guards against over-strict validation.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from omnimarket.models.work_ledger_graph.model_work_ledger_graph import (
    EnumLedgerEdgeKind,
    EnumWorkLedgerGraphQuery,
    EnumWorkLedgerGraphQueryStatus,
    ModelLedgerGraphEdge,
    ModelLedgerGraphRow,
    ModelWorkLedgerGraph,
    ModelWorkLedgerGraphComputeRequest,
    ModelWorkLedgerGraphQueryRequest,
    ModelWorkLedgerGraphQueryResult,
)
from omnimarket.nodes.node_work_ledger_graph_compute.handlers.handler_work_ledger_graph import (
    HandlerWorkLedgerGraph,
)
from omnimarket.nodes.node_work_ledger_graph_query_effect.handlers.handler_work_ledger_graph_query import (
    HandlerWorkLedgerGraphQuery,
)

pytestmark = pytest.mark.unit

Q = EnumWorkLedgerGraphQuery
LINES = [
    # pr 1: open, its lane's claim is closed, no handoff -> no live owner
    "2026-11-17T10:00:00Z | CLAIM | lane=a | ticket=OMN-1 | x",
    "2026-11-17T10:01:00Z | STATUS | lane=a | pr=omnimarket#1 | head=111111111111aaaa | x",
    "2026-11-17T10:02:00Z | TERMINAL | lane=a | closes-CLAIM=2026-11-17T10:00:00Z | outcome=partial | x",
]


@pytest.fixture
def graph() -> ModelWorkLedgerGraph:
    rows = tuple(
        ModelLedgerGraphRow(
            row_id=f"r{i}",
            row_ts=line.split(" | ")[0],
            row_type=line.split(" | ")[1],
            raw_row=line,
        )
        for i, line in enumerate(LINES, 1)
    )
    return HandlerWorkLedgerGraph().handle(
        ModelWorkLedgerGraphComputeRequest(rows=rows)
    )


def _sealed(graph: ModelWorkLedgerGraph, **update: object) -> ModelWorkLedgerGraph:
    """Corrupt a graph, then re-hash it so the corruption itself is sealed in."""
    corrupted = graph.model_copy(update=update)
    unhashed = corrupted.model_copy(update={"content_sha256": ""})
    canonical = json.dumps(
        unhashed.model_dump(mode="json"),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    )
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return corrupted.model_copy(update={"content_sha256": digest})


async def _ask(
    query: Q, graph: ModelWorkLedgerGraph | None = None, path: str | None = None
) -> ModelWorkLedgerGraphQueryResult:
    return await HandlerWorkLedgerGraphQuery().handle_async(
        ModelWorkLedgerGraphQueryRequest(query=query, graph=graph, graph_path=path)
    )


def _error(result: ModelWorkLedgerGraphQueryResult, needle: str) -> None:
    assert result.status is EnumWorkLedgerGraphQueryStatus.ERROR, result.error
    assert result.answers == ()
    assert result.error
    assert needle in result.error


@pytest.mark.parametrize("query", list(Q))
async def test_valid_graph_control(query: Q, graph: ModelWorkLedgerGraph) -> None:
    result = await _ask(query, graph=graph)
    assert result.status is EnumWorkLedgerGraphQueryStatus.OK
    assert result.error is None


async def test_valid_graph_still_answers(graph: ModelWorkLedgerGraph) -> None:
    result = await _ask(Q.OPEN_PRS_NO_LIVE_OWNER, graph=graph)
    assert result.status is EnumWorkLedgerGraphQueryStatus.OK
    assert [a.subject for a in result.answers] == ["pr:omnimarket#1"]


@pytest.mark.parametrize("query", list(Q))
async def test_error_non_utf8_file(query: Q, tmp_path: Path) -> None:
    path = tmp_path / "graph.json"
    path.write_bytes(b"\xff\xfe")
    _error(await _ask(query, path=str(path)), "unreadable")


@pytest.mark.parametrize("query", list(Q))
async def test_error_duplicate_row_nodes(query: Q, graph: ModelWorkLedgerGraph) -> None:
    corrupted = _sealed(
        graph, rows=(*graph.rows, graph.rows[0]), row_count=graph.row_count + 1
    )
    _error(await _ask(query, graph=corrupted), "duplicate row")


@pytest.mark.parametrize("query", list(Q))
async def test_error_dangling_edge(query: Q, graph: ModelWorkLedgerGraph) -> None:
    edge = ModelLedgerGraphEdge(
        row_id="r404",
        kind=EnumLedgerEdgeKind.NAMES_PR,
        target="pr:omnimarket#404",
    )
    corrupted = _sealed(
        graph,
        edges=(*graph.edges, edge),
        entity_count=graph.entity_count + 1,
    )
    _error(await _ask(query, graph=corrupted), "unknown row")


@pytest.mark.parametrize("query", list(Q))
async def test_error_wrong_entity_count(query: Q, graph: ModelWorkLedgerGraph) -> None:
    corrupted = _sealed(graph, entity_count=graph.entity_count + 1)
    _error(await _ask(query, graph=corrupted), "entity_count")
