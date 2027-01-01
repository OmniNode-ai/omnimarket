# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26662: a refused ledger kind leaves only its dependent counts unread."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from threading import Barrier

import pytest

from omnimarket.handlers.ledger_rows_unreadable_error import LedgerRowsUnreadableError
from omnimarket.nodes.node_floor_compare_effect.handlers import adapter_floor_sources
from omnimarket.nodes.node_floor_compare_effect.handlers.adapter_floor_sources import (
    SRC_LEDGER,
    Book,
    counts_at,
    friction_at,
    load_book,
    load_friction_rules,
)
from tests.nodes.node_floor_compare_effect.support import NOW
from tests.nodes.node_floor_compare_effect.test_backfill_history import (
    DAY,
    HS,
    heartbeat,
    ledger_source,
    planted_day,
    row,
)

pytestmark = pytest.mark.unit


def read_without(tmp_path: Path, failed: str) -> Book:
    start = NOW - DAY
    rows = heartbeat(start, 24) + planted_day(
        start + timedelta(minutes=10), done=2, partial=1, claims=6
    )
    rows.append(row(start + timedelta(hours=2), "FRICTION", "no free slot"))
    source = ledger_source(rows)

    def refusing(
        reader: str,
        since: datetime,
        until: datetime,
        *,
        kinds: tuple[str, ...],
        timeout_s: float,
    ) -> tuple[str, ...]:
        if failed in kinds:
            raise LedgerRowsUnreadableError("answer too large")
        return source(reader, since, until, kinds=kinds, timeout_s=timeout_s)

    return load_book(
        HS,
        {},
        tmp_path,
        start,
        (SRC_LEDGER,),
        until=NOW,
        ledger_source=refusing,
    )


def test_status_failure_keeps_lane_counts(tmp_path: Path) -> None:
    book = read_without(tmp_path, "STATUS")
    counts = counts_at(book, HS, NOW, SRC_LEDGER)
    assert counts["lanes_started"] == 6
    assert counts["lanes_ended:done"] == 2
    assert "capacity_refusals" not in counts
    assert book.notes == [
        "the ledger read of STATUS rows failed (answer too large): the counts that need them are unread"
    ]


def test_terminal_failure_leaves_lane_ends_unread(tmp_path: Path) -> None:
    book = read_without(tmp_path, "TERMINAL")
    counts = counts_at(book, HS, NOW, SRC_LEDGER)
    assert "lanes_ended:done" not in counts
    assert counts["lanes_started"] == 6


def test_friction_failure_leaves_no_friction_rows(tmp_path: Path) -> None:
    book = read_without(tmp_path, "FRICTION")
    assert not book.friction_rows
    assert "capacity_refusals" not in counts_at(book, HS, NOW, SRC_LEDGER)
    assert friction_at(book, HS, NOW, load_friction_rules(HS)) == ({}, {})


def test_rows_loader_reads_whole_ranges_concurrently(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    start = NOW - 3 * DAY
    ready = Barrier(len(HS.ledger_row_kinds))

    def read(
        reader: str,
        since: datetime,
        until: datetime,
        *,
        kinds: tuple[str, ...],
        timeout_s: float,
    ) -> tuple[str, ...]:
        ready.wait(timeout=5)
        assert (reader, since, until, timeout_s) == (
            "factory-floor",
            start,
            NOW,
            HS.ledger_read_timeout_seconds,
        )
        (kind,) = kinds
        if kind == "STATUS":
            raise LedgerRowsUnreadableError("answer too large")
        if kind == "TERMINAL":
            return tuple(heartbeat(start, 72))
        if kind == "CLAIM":
            return (row(NOW, "CLAIM", "lane=x"),)
        return ()

    monkeypatch.setattr(adapter_floor_sources, "read_ledger_rows_range_via_node", read)
    book = load_book(
        HS,
        {HS.ledger_read_command_env: "configured"},
        tmp_path,
        start,
        (SRC_LEDGER,),
        until=NOW,
    )
    counts = counts_at(book, HS, NOW, SRC_LEDGER)
    assert counts["lanes_started"] == 1
    assert counts["lanes_ended:done"] == 0
    assert "capacity_refusals" not in counts
    assert any("STATUS rows failed (answer too large)" in note for note in book.notes)
