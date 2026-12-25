# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28189: a long span of ledger rows is read a week at a time.

On 2026-12-22 one read over 83 days was refused as stale on both hosts that archive ledger details; 21 days answered.
"""

from __future__ import annotations

import datetime as dt
import os
from pathlib import Path

import pytest

from omnimarket.handlers.ledger_rows_unreadable_error import LedgerRowsUnreadableError
from omnimarket.nodes.node_retention_cleanup.handlers.handler_retention_ledger_rows import (
    HandlerRetentionLedgerRows,
)
from omnimarket.nodes.node_retention_cleanup.models.model_retention_ledger_rows import (
    ModelRetentionLedgerRowsRequest,
    ModelRetentionLedgerRowsResult,
)

pytestmark = pytest.mark.unit
NOW = dt.datetime(2026, 12, 22, 9, 30, tzinfo=dt.UTC)


class _Store:
    """Answers a span of up to a week, as the store does in time, and refuses the piece that holds ``unread``."""

    def __init__(self, unread: dt.datetime | None = None) -> None:
        self.unread = unread
        self.spans: list[tuple[dt.datetime, dt.datetime]] = []

    def __call__(
        self, reader: str, since: dt.datetime, until: dt.datetime | None = None
    ) -> tuple[str, ...]:
        assert until is not None
        self.spans.append((since, until))
        if until - since > dt.timedelta(days=7):
            raise LedgerRowsUnreadableError("node-stale")
        if self.unread is not None and since <= self.unread < until:
            raise LedgerRowsUnreadableError("node-stale")
        cited = dt.datetime(2026, 10, 20, tzinfo=dt.UTC)
        return ("x | detail=/a/row-1.txt",) if since <= cited < until else ()


def _read(tmp_path: Path, store: _Store) -> ModelRetentionLedgerRowsResult:
    files = [tmp_path / name for name in ("row-1.txt", "row-2.txt")]
    stamp = dt.datetime(2026, 10, 1, tzinfo=dt.UTC).timestamp()
    for file in files:
        file.write_text("x")
        os.utime(file, (stamp, stamp))
    return HandlerRetentionLedgerRows(store).handle(
        ModelRetentionLedgerRowsRequest(
            reader="retention-cleanup", files=tuple(map(str, files)), now=NOW
        )
    )


def test_ledger_rows_in_pieces_cover_the_span_without_a_gap(tmp_path: Path) -> None:
    store = _Store()
    result = _read(tmp_path, store)
    assert (result.error, result.cited_names) == ("", {"row-1.txt"})
    assert store.spans[0][0] == dt.datetime(2026, 9, 30, tzinfo=dt.UTC)
    assert store.spans[-1][1] == NOW
    ends, starts = [e for _, e in store.spans[:-1]], [s for s, _ in store.spans[1:]]
    assert ends == starts


def test_ledger_rows_in_pieces_one_unread_piece_is_an_error(tmp_path: Path) -> None:
    result = _read(tmp_path, _Store(unread=dt.datetime(2026, 12, 1, tzinfo=dt.UTC)))
    assert "node-stale" in result.error
    assert result.cited_names == frozenset()
