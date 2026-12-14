# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27273: no single answer of a rows read passes the query node's answer bound.

The live ledger file is 1573206 bytes against the node's bound of 917516 bytes (OMN-27272 limited the rows
query and OMN-27273's command read halves a refused window, but the reader's own paging still asked for pages
sized by a fixed page_size). The reader now cuts the page it asks for in half when the node refuses one for its
bound, follows next_cursor from the same row, and merges the slices in order without a repeat.
"""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_work_ledger_reader_effect.models import (
    EnumReaderStatus,
    ModelPointAnswer,
    ModelPointQuery,
)
from tests.unit.nodes.node_work_ledger_reader_effect.test_reader_rows_window import (
    SEAM_NOW,
    reader,
    rows_request,
)

pytestmark = pytest.mark.unit

BOUND = 917_516
LIVE_BYTES = 1_573_206
ROW_COUNT = 2_000


def _fixture() -> tuple[str, ...]:
    """ROW_COUNT rows whose lines add up to the recorded live size."""
    base, extra = divmod(LIVE_BYTES, ROW_COUNT)
    rows = tuple(
        f"{i:06d}".ljust(base + (1 if i < extra else 0), "x") for i in range(ROW_COUNT)
    )
    assert sum(len(r) for r in rows) == LIVE_BYTES
    return rows


class BoundedNode:
    """A query node over the fixture: a page over BOUND bytes is refused with the node's own text."""

    def __init__(self, rows: tuple[str, ...]) -> None:
        self._rows = rows
        self.sizes: list[int] = []
        self.requests: list[ModelPointQuery] = []

    def read(self, query: ModelPointQuery) -> ModelPointAnswer:
        self.requests.append(query)
        start = int(query.cursor or 0)
        page = self._rows[start : start + (query.page_size or 1)]
        size = sum(len(r) for r in page)
        if size > BOUND:
            return ModelPointAnswer(
                error=(
                    "node-error:node refused the request: the rows answer would be "
                    f"{size} bytes against the bound of {BOUND} bytes, so it was not sent"
                )
            )
        self.sizes.append(size)
        stop = start + len(page)
        return ModelPointAnswer(
            lines=page,
            matched=len(self._rows),
            watermark=SEAM_NOW,
            next_cursor=str(stop) if stop < len(self._rows) else None,
        )


def test_ledger_read_bounded_slices_no_answer_passes_the_bound() -> None:
    rows = _fixture()
    node = BoundedNode(rows)
    result = reader(node, clock=SEAM_NOW, page_size=ROW_COUNT, max_pages=50).handle(
        rows_request(window_hours=720)
    )
    assert result.status is EnumReaderStatus.OK, result.reason
    assert result.lines == rows
    assert len(set(result.lines)) == ROW_COUNT
    assert node.sizes
    assert max(node.sizes) <= BOUND
    assert sum(node.sizes) == LIVE_BYTES


def test_a_row_alone_over_the_bound_is_a_typed_unreadable_never_empty_ok() -> None:
    node = BoundedNode(("y" * (BOUND + 1),))
    result = reader(node, clock=SEAM_NOW, page_size=64, max_pages=50).handle(
        rows_request(window_hours=24)
    )
    assert result.status is EnumReaderStatus.UNREADABLE
    assert "page-over-answer-bound-at-page-size-1" in result.reason
    assert result.lines == ()


def test_another_refusal_is_not_cut_in_half() -> None:
    class Refuses:
        calls = 0

        def read(self, query: ModelPointQuery) -> ModelPointAnswer:
            self.calls += 1
            return ModelPointAnswer(error="node-error:projection unavailable")

    node = Refuses()
    result = reader(node, clock=SEAM_NOW, page_size=64, max_pages=50).handle(
        rows_request(window_hours=24)
    )
    assert result.status is EnumReaderStatus.UNREADABLE
    assert node.calls == 1
