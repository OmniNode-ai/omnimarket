# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A projection row identity must name one record regardless of input order."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from omnimarket.models.work_ledger_graph.model_work_ledger_graph import (
    ModelLedgerGraphRow,
    ModelWorkLedgerGraphComputeRequest,
)
from omnimarket.nodes.node_work_ledger_graph_compute.handlers.handler_work_ledger_graph import (
    HandlerWorkLedgerGraph,
)

pytestmark = pytest.mark.unit

ROW = ModelLedgerGraphRow(
    row_id="r1",
    row_ts="2026-11-17T10:00:00Z",
    row_type="CLAIM",
    raw_row="2026-11-17T10:00:00Z | CLAIM | lane=a | ticket=OMN-1 | text",
)
OTHER = ModelLedgerGraphRow(
    row_id="r2",
    row_ts="2026-11-17T10:01:00Z",
    row_type="STATUS",
    raw_row="2026-11-17T10:01:00Z | STATUS | lane=a | pr=omnimarket#1 | text",
)


def _graph(rows: tuple[ModelLedgerGraphRow, ...]) -> str:
    return (
        HandlerWorkLedgerGraph()
        .handle(ModelWorkLedgerGraphComputeRequest(rows=rows))
        .model_dump_json()
    )


def test_identical_duplicates_keep_the_same_graph() -> None:
    assert _graph((ROW, ROW, OTHER)) == _graph((OTHER, ROW, ROW))
    assert _graph((ROW, ROW, OTHER)) == _graph((ROW, OTHER))


def test_distinct_rows_keep_the_same_graph() -> None:
    assert _graph((ROW, OTHER)) == _graph((OTHER, ROW))


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("raw_row", ROW.raw_row + " amended"),
        ("row_ts", "2026-11-17T11:00:00Z"),
        ("row_type", "STATUS"),
    ],
)
def test_rejects_conflicting_rows_in_both_orders(field: str, value: str) -> None:
    conflict = ROW.model_copy(update={field: value})
    messages = []
    for rows in ((ROW, conflict), (conflict, ROW)):
        with pytest.raises(ValidationError) as excinfo:
            ModelWorkLedgerGraphComputeRequest(rows=rows)
        messages.append(excinfo.value.errors()[0]["msg"])
    assert messages[0] == messages[1]
    assert "conflicting rows share row_id" in messages[0]
