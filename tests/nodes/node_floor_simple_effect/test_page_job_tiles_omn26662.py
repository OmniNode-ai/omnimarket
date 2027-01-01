# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Front page tiles for how jobs ended, the RSD share and merges today, each with its reading time (OMN-26662)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from omnimarket.models.floor_17a import ModelFloorNumber
from omnimarket.nodes.node_floor_simple_effect.handlers.handler_floor_simple_tick import (
    HandlerFloorSimpleTick,
)
from omnimarket.nodes.node_reading_writer_effect.adapters.ledger_adapters import (
    evidence_row_from_text,
)
from tests.nodes.node_floor_simple_effect.support import build_home
from tests.nodes.node_floor_simple_effect.test_golden_chain_floor_simple import (
    run,
    written,
)

pytestmark = pytest.mark.unit

NOW = datetime(2026, 11, 5, 15, 30, tzinfo=UTC)


def _row(row_type: str, minutes_ago: int, lane: str, **cells: str):
    stamp = (NOW - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")
    body = " | ".join(f"{k}={v}" for k, v in cells.items())
    row = evidence_row_from_text(
        f"{stamp} | {row_type} | lane={lane} | ticket=OMN-1 | {body} | text"
    )
    assert row is not None
    return row


def test_a_job_counts_once_by_its_newest_end_inside_the_day() -> None:
    ends = (
        _row("TERMINAL", 60, "a", outcome="partial"),
        _row("TERMINAL", 5, "a", outcome="done"),
        _row("TERMINAL", 10, "b", outcome="blocked"),
        _row("TERMINAL", 25 * 60, "old", outcome="done"),
    )
    claims = (
        _row("CLAIM", 70, "a", arm="rsd"),
        _row("CLAIM", 61, "a", arm="rsd"),
        _row("CLAIM", 12, "b", arm="control"),
        _row("CLAIM", 25 * 60, "old", arm="rsd"),
    )
    got = HandlerFloorSimpleTick.job_counts(ends, claims, NOW, 24)
    assert dict(got.outcomes) == {"done": 1, "blocked": 1}
    assert (got.claimed, got.claimed_rsd, got.read_at) == (2, 1, NOW)


def test_merged_today_reads_the_newest_day_and_says_when_evidence_is_unread() -> None:
    record = {
        "floor": {
            "merged_running": {
                "generated_at": "2026-11-05T15:29:00Z",
                "days": [{"local_date": "2026-11-05", "merged": 61, "running": 13}],
                "evidence_unread": ["x"],
            }
        }
    }
    got = HandlerFloorSimpleTick.merged_today(record)
    assert got is not None
    assert (got.merged, got.seen_running, got.evidence_unread) == (61, 13, True)
    assert HandlerFloorSimpleTick.merged_today({"floor": {}}) is None
    assert HandlerFloorSimpleTick.merged_today(None) is None


def test_the_written_page_carries_the_three_tiles_unread_never_zero(
    tmp_path: Path,
) -> None:
    home = build_home(tmp_path)
    run(home)
    tiles: dict[str, ModelFloorNumber] = {n.key: n for n in written(home).numbers}
    assert set(tiles) >= {"jobs_ended", "rsd_share", "merged_today"}
    # the fixture record carries no merged-running section, so that tile is unread
    assert (tiles["merged_today"].value, tiles["merged_today"].read) == (
        "unread",
        False,
    )


def test_the_front_page_prints_each_tile_reading_time() -> None:
    page = Path(__file__).parents[3] / (
        "src/omnimarket/nodes/node_factory_floor_publish_effect/page/simple.html"
    )
    assert "clock(n.read_at)" in page.read_text()
