# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26674: the quota reading lists the top five callers with count and share of the drain.

The unlogged part of the drain (calls GitHub counted that no host log holds) is its own
entry, ranked with the lanes by count.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from omnimarket.nodes.node_lane_github_budget_effect.handlers.handler_lane_github_budget import (
    quota_consumers,
)

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 15, 16, 0, 0, tzinfo=UTC)
CALLERS = [
    ("lane-alpha", 40),
    ("lane-bravo", 30),
    ("lane-charlie", 20),
    ("lane-delta", 10),
    ("lane-echo", 5),
    ("lane-foxtrot", 3),
    ("lane-golf", 2),
]


def _log(tmp_path: Path) -> Path:
    stamp = "2026-12-15T15:50:00Z"
    log = tmp_path / "gh-calls.log"
    log.write_text(
        "".join(
            f"{stamp}\t{lane}\tenv\tread\tGET\t-\t0\tallowed\n"
            for lane, count in CALLERS
            for _ in range(count)
        )
    )
    return log


def test_shares_list_top_five_with_count_and_percent_of_the_drain(tmp_path):
    # drain = 5000 - 4800 = 200; logged = 110; unlogged = 90
    result = quota_consumers(_log(tmp_path), 4800, NOW)
    assert result["shares"] == [
        {"caller": "unlogged", "count": 90, "percent": 45.0},
        {"caller": "lane-alpha", "count": 40, "percent": 20.0},
        {"caller": "lane-bravo", "count": 30, "percent": 15.0},
        {"caller": "lane-charlie", "count": 20, "percent": 10.0},
        {"caller": "lane-delta", "count": 10, "percent": 5.0},
    ]


def test_no_unlogged_part_adds_no_unlogged_entry(tmp_path):
    result = quota_consumers(_log(tmp_path), 4890, NOW)  # drain 110 == logged
    assert [row["caller"] for row in result["shares"]] == [
        "lane-alpha",
        "lane-bravo",
        "lane-charlie",
        "lane-delta",
        "lane-echo",
    ]
    assert all(row["caller"] != "unlogged" for row in result["shares"])


def test_unread_log_has_no_shares(tmp_path):
    assert quota_consumers(tmp_path / "missing.log", 4800, NOW)["shares"] == []
