# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 Amendment 23 fixer f9, item 1: a local-day bar keeps its tokens and cost.

Fixer f2 cut the 7-day chart at local midnight, but outside UTC the bars showed task counts
only (no tokens, no cost), which hides spend for an operator in Asia/Kolkata.

Failure modes: a local-day bar has tasks but no tokens or cost (F1); a bar sums the UTC day
instead of the local day, so a task near midnight is totalled on the wrong bar (F2); a bar's
tokens or cost differ from the sum of its own records (F3); the UTC-offset-0 chart changes (F4);
an empty local day reads as unmeasured instead of zero (F5).
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from omnimarket.nodes.node_onex_setup_effect.cli_usage import read_usage
from tests.test_omn19977_metering_renders_the_row import _seed_events

pytestmark = [pytest.mark.unit, pytest.mark.timeout(90)]

NOW = datetime(2026, 12, 5, 18, 35, tzinfo=UTC)  # 00:05 on 6 December in Kolkata
# (id, instant, tokens in, tokens out, cost): near local and UTC midnights on purpose.
RUNS = (
    (
        "a",
        datetime(2026, 12, 5, 18, 32, tzinfo=UTC),
        100,
        10,
        "0.5",
    ),  # 00:02 on the 6th
    (
        "b",
        datetime(2026, 12, 5, 17, 0, tzinfo=UTC),
        200,
        20,
        "0.25",
    ),  # 22:30 on the 5th
    ("c", datetime(2026, 12, 4, 20, 0, tzinfo=UTC), 300, 30, "1.5"),  # 01:30 on the 5th
    ("d", datetime(2026, 12, 4, 18, 29, tzinfo=UTC), 400, 40, "2"),  # 23:59 on the 4th
    (
        "e",
        datetime(2026, 12, 2, 5, 0, tzinfo=UTC),
        500,
        50,
        "0.125",
    ),  # 10:30 on the 2nd
    ("f", datetime(2026, 12, 2, 12, 0, tzinfo=UTC), 600, 60, "3"),  # 17:30 on the 2nd
)


@pytest.fixture
def zone(monkeypatch: pytest.MonkeyPatch) -> Iterator[object]:
    def use(name: str) -> None:
        monkeypatch.setenv("TZ", name)
        time.tzset()

    yield use
    monkeypatch.undo()
    time.tzset()


def _expected(db_runs: tuple[tuple[str, datetime, int, int, str], ...], day: object):
    """What the records themselves say for one local day (summed independently)."""
    mine = [r for r in db_runs if r[1].astimezone().date() == day]
    return (
        len(mine),
        sum(r[2] + r[3] for r in mine),
        sum((Decimal(r[4]) for r in mine), Decimal(0)),
    )


def _chart(tmp_path: Path):
    db = tmp_path / "delegation.sqlite"
    _seed_events(db, RUNS)
    return read_usage(db_path=db, tests_path=tmp_path / "none.json", now=NOW)


def test_every_kolkata_bar_carries_the_totals_of_its_own_records(
    tmp_path: Path, zone
) -> None:
    zone("Asia/Kolkata")
    usage = _chart(tmp_path)
    assert len(usage.days) == 7
    for bar in usage.days:
        tasks, tokens, cost = _expected(RUNS, bar.day)
        assert bar.tasks == tasks, bar.day
        assert bar.tokens == tokens, bar.day
        assert bar.spent_usd == cost, bar.day
    assert sum(b.tasks for b in usage.days) == 6
    assert usage.days[-1].tasks == usage.handled_today == 1
    assert usage.days[-2].tokens == 200 + 20 + 300 + 30  # the 5th: b and c, local day


def test_a_utc_day_with_no_stored_row_stays_not_totalled(tmp_path: Path, zone) -> None:
    """F4: at offset 0 nothing changes; a day with no folded row is counted, not summed."""
    zone("UTC")
    usage = _chart(tmp_path)
    for bar in usage.days:
        tasks, _, _ = _expected(RUNS, bar.day)
        assert bar.tasks == tasks, bar.day
        if tasks:
            assert (bar.tokens, bar.spent_usd, bar.untotalled) == (None, None, tasks)


def test_an_empty_kolkata_day_is_zero_not_unmeasured(tmp_path: Path, zone) -> None:
    zone("Asia/Kolkata")
    usage = _chart(tmp_path)
    empty = usage.days[0]  # 30 November: nothing recorded
    assert (empty.tasks, empty.tokens, empty.spent_usd) == (0, 0, Decimal(0))


def test_a_utc_chart_with_stored_rows_is_the_stored_rows(tmp_path: Path, zone) -> None:
    """F4: at offset 0 the bars are still the folded rows `onex metering --day` prints."""
    from omnimarket import pricing
    from omnimarket.local_deployment.tenant_identity import mint_local_tenant_identity
    from omnimarket.projection import sqlite_metering_summary
    from tests.test_omn19977_metering_renders_the_row import _served_row

    zone("UTC")
    db = tmp_path / "delegation.sqlite"
    _seed_events(db, RUNS)
    tenant = str(mint_local_tenant_identity(db_path=db).tenant_uuid)
    baseline = pricing.resolve_baseline_model(overlay={}, store={}).model
    sqlite_metering_summary.refresh_metering_summary(
        db, tenant, baseline, NOW + timedelta(hours=1)
    )
    usage = read_usage(db_path=db, tests_path=tmp_path / "none.json", now=NOW)
    seen = 0
    for bar in usage.days:
        tasks, tokens, cost = _expected(RUNS, bar.day)
        if not tasks:
            continue
        row = _served_row(db, tenant, "day", bar.day.isoformat(), baseline)[
            "summary_json"
        ]
        assert bar.tasks == row["runs_total"] == tasks
        assert bar.tokens == row["tokens_in"] + row["tokens_out"] == tokens
        assert bar.spent_usd == Decimal(str(row["spend_usd"])) == cost
        seen += 1
    assert seen == 3
