# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 Amendment 23 fixer f2, item 7: the 7-day chart's days are the person's days.

Seen by reviewer g3: the chart cut its days at UTC midnight while "tasks today" cut at local
midnight, so in Asia/Kolkata the last bar and the "tasks today" figure disagreed for the
hours after local midnight (here 00:05 on 6 December: UTC still says 5 December).

Failure modes: the last bar is dated with the UTC day (F1); a task at 22:30 local on the
5th is counted on the 6th or not at all (F2); the last bar and "tasks today" differ (F3).
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from omnimarket.nodes.node_onex_setup_effect.cli_usage import read_usage
from tests.test_omn19977_metering_renders_the_row import _seed_events

pytestmark = [pytest.mark.unit, pytest.mark.timeout(90)]


@pytest.fixture
def kolkata(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("TZ", "Asia/Kolkata")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


def test_the_last_bar_is_the_local_day_and_matches_tasks_today(
    tmp_path: Path, kolkata: None
) -> None:
    now = datetime(2026, 12, 5, 18, 35, tzinfo=UTC)  # 00:05 on 6 December in Kolkata
    db = tmp_path / "delegation.sqlite"
    _seed_events(
        db,
        (
            (
                "early",
                datetime(2026, 12, 4, 20, 0, tzinfo=UTC),
                0,
                0,
                None,
            ),  # 01:30 on the 5th
            (
                "late",
                datetime(2026, 12, 5, 17, 0, tzinfo=UTC),
                0,
                0,
                None,
            ),  # 22:30 on the 5th
            (
                "after",
                datetime(2026, 12, 5, 18, 32, tzinfo=UTC),
                0,
                0,
                None,
            ),  # 00:02 on the 6th
        ),
    )
    usage = read_usage(db_path=db, tests_path=tmp_path / "none.json", now=now)
    assert usage.days[-1].day == date(2026, 12, 6)
    assert usage.days[-1].tasks == 1
    assert usage.days[-2].day == date(2026, 12, 5)
    assert usage.days[-2].tasks == 2
    assert usage.days[-1].tasks == usage.handled_today
