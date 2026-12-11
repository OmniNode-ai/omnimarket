# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The reader pages a window by slice so no single answer passes the read node's answer bound (OMN-27273).

The live ledger measured 1573206 bytes against the bound of 917516 bytes. The reader asked for pages of the
overlay's ``page_size`` rows; a page of that many rows passed the bound, the node refused it, and the guards that
read through the reader timed out. The reader now halves the page it asks for when the node refuses a page for its
bound, keeps the smaller page for the rest of the window, follows ``next_cursor``, and returns every row once, in
order. A single row over the bound is a typed error naming the bound, never a hang or an empty answer.
(Continues OMN-27272 and OMN-27273: omnimarket#7613, omnimarket#7615.)
"""

from __future__ import annotations

import re
from datetime import timedelta
from pathlib import Path

import pytest

from omnimarket.nodes.node_work_ledger_reader_effect.adapters import InMemoryEventSink
from omnimarket.nodes.node_work_ledger_reader_effect.handlers import (
    HandlerWorkLedgerReader,
)
from omnimarket.nodes.node_work_ledger_reader_effect.models import (
    EnumReaderQuery,
    EnumReaderStatus,
    ModelPointAnswer,
    ModelPointQuery,
    ModelReaderRequest,
)
from omnimarket.nodes.node_work_ledger_reader_effect.overlay import load_overlay
from tests.unit.nodes.node_work_ledger_query_effect.state_fixtures import (
    NOW,
    WATERMARK,
)

pytestmark = pytest.mark.unit

EXAMPLE = (
    Path(__file__).resolve().parents[4]
    / "src/omnimarket/nodes/node_work_ledger_reader_effect/overlay.example.yaml"
)
TOPICS = {
    "reader_answered": "onex.evt.omnimarket.work-ledger-reader-answered.v1",
    "reader_refused": "onex.evt.omnimarket.work-ledger-reader-refused.v1",
}
LIVE_LEDGER_BYTES = 1573206
ANSWER_BOUND_BYTES = 917516
ROWS = 1000


def ledger_lines(total_bytes: int = LIVE_LEDGER_BYTES, count: int = ROWS) -> list[str]:
    """``count`` row lines whose lengths sum to exactly ``total_bytes``, each one distinct."""
    base, extra = divmod(total_bytes, count)
    lines = []
    for n in range(count):
        head = f"2026-12-11T12:{n // 60:02d}:{n % 60:02d}Z | STATUS | lane=l{n:04d} | "
        size = base + (1 if n < extra else 0)
        lines.append(head + "x" * (size - len(head)))
    assert sum(len(line) for line in lines) == total_bytes
    return lines


class BoundedNode:
    """The query node: pages by ``page_size`` after a cursor and refuses a page over the bound."""

    def __init__(self, lines: list[str]) -> None:
        self.lines = lines
        self.requests: list[ModelPointQuery] = []
        self.answered_bytes: list[int] = []

    def read(self, query: ModelPointQuery) -> ModelPointAnswer:
        self.requests.append(query)
        start = int(query.cursor.split("-")[1]) if query.cursor else 0
        page = self.lines[start : start + (query.page_size or 1000)]
        size = sum(len(line) for line in page)
        if size > ANSWER_BOUND_BYTES:
            return ModelPointAnswer(
                error=(
                    "node-error:node refused the request: the rows answer would be "
                    f"{size} bytes against the bound of {ANSWER_BOUND_BYTES} bytes, "
                    "so it was not sent"
                )
            )
        self.answered_bytes.append(size)
        end = start + len(page)
        return ModelPointAnswer(
            lines=tuple(page),
            matched=len(self.lines),
            watermark=WATERMARK,
            next_cursor=f"after-{end}" if end < len(self.lines) else None,
        )


def reader(node: BoundedNode, page_size: int) -> HandlerWorkLedgerReader:
    base = load_overlay({"ONEX_LEDGER_READER_OVERLAY": str(EXAMPLE)})
    ov = base.model_copy(
        update={
            "moved_readers": ("r",),
            "page_size": page_size,
            "max_pages": 150,
            "range_max_pages": None,
        }
    )
    return HandlerWorkLedgerReader(
        ov, node, InMemoryEventSink(), clock=lambda: NOW, topics=TOPICS
    )


def whole_window() -> ModelReaderRequest:
    return ModelReaderRequest(
        reader="r", query=EnumReaderQuery.ROWS, since=NOW - timedelta(days=2)
    )


def test_ledger_read_halves_refused_window_pages_every_answer_under_the_bound() -> None:
    lines = ledger_lines()
    assert sum(len(line) for line in lines) == LIVE_LEDGER_BYTES
    node = BoundedNode(lines)
    result = reader(node, page_size=ROWS).handle(whole_window())
    assert result.status is EnumReaderStatus.OK, result.reason
    assert list(result.lines) == lines
    assert len(set(result.lines)) == len(lines)
    assert node.answered_bytes
    assert max(node.answered_bytes) <= ANSWER_BOUND_BYTES


def test_a_page_size_that_fits_is_never_halved() -> None:
    node = BoundedNode(ledger_lines())
    result = reader(node, page_size=100).handle(whole_window())
    assert result.status is EnumReaderStatus.OK, result.reason
    assert {q.page_size for q in node.requests} == {100}


def test_the_smaller_page_is_kept_for_the_rest_of_the_window() -> None:
    node = BoundedNode(ledger_lines())
    reader(node, page_size=ROWS).handle(whole_window())
    refused = sum(1 for q in node.requests if q.page_size == ROWS)
    assert refused == 1


def test_ledger_read_smallest_page_refusal_names_the_bound_and_never_hangs() -> None:
    node = BoundedNode(ledger_lines(total_bytes=ANSWER_BOUND_BYTES * 3, count=2))
    result = reader(node, page_size=ROWS).handle(whole_window())
    assert result.status is EnumReaderStatus.UNREADABLE
    assert re.search(r"over-answer-bound", result.reason)
    assert str(ANSWER_BOUND_BYTES) in result.reason
    assert result.lines == ()
    assert [q.page_size for q in node.requests][-1] == 1
