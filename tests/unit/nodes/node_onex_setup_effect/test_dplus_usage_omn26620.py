# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""AC26 (OMN-26620): every number on the D+ pages comes from an existing reader.

Failure modes:
  U1  a day's figures differ from the stored metering row `onex metering` prints.
  U2  a machine with no store reports zeros instead of nothing measured.
  U3  a day whose row is missing or stale shows a recomputed or stale figure.
  U4  the read writes to the store.
  U5  the last test time or answer time of a model is not the saved one.
"""

from __future__ import annotations

import json
import time
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from omnimarket import pricing
from omnimarket.projection import sqlite_metering_summary
from tests.test_omn19977_metering_renders_the_row import (
    AS_OF,
    _install,
    _seed_events,
    _served_row,
    _store_digest,
)

pytestmark = [pytest.mark.unit, pytest.mark.timeout(90)]


def _read(db: Path, tests: Path | None = None):
    from omnimarket.nodes.node_onex_setup_effect.cli_usage import read_usage

    return read_usage(db, tests_path=tests or db.parent / "model_tests.json", now=AS_OF)


def test_days_are_the_served_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """U1, U4."""
    # Amended 2026-12-06 (OMN-26620 Amendment 23, item 7): the chart's days are the
    # machine's local days now, so the stored UTC-day rows are used only in UTC.
    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    try:
        _days_are_the_served_rows(tmp_path)
    finally:
        monkeypatch.undo()
        time.tzset()


def _days_are_the_served_rows(tmp_path: Path) -> None:
    db, tenant = _install(tmp_path, refresh=False)
    baseline = pricing.resolve_baseline_model(overlay={}, store={}).model
    sqlite_metering_summary.refresh_metering_summary(db, tenant, baseline, AS_OF)
    before = _store_digest(db)
    usage = _read(db)
    assert _store_digest(db) == before
    assert [d.day for d in usage.days] == [
        AS_OF.date() - timedelta(days=back) for back in range(6, -1, -1)
    ]
    today = usage.days[-1]
    served = _served_row(db, tenant, "day", AS_OF.date().isoformat(), baseline)
    summary = served["summary_json"]
    assert today.tasks == summary["runs_total"] == 2
    assert today.tokens == summary["tokens_in"] + summary["tokens_out"]
    assert [m.model for m in today.by_model] == [
        m["model"] for m in summary["by_model"]
    ]
    assert usage.days[0].tasks == 0
    assert usage.days[0].saved_usd == Decimal(0)
    assert usage.handled_today == 2
    assert usage.kept_today == 0


def test_no_store_measures_nothing(tmp_path: Path) -> None:
    """U2."""
    usage = _read(tmp_path / "delegation.sqlite")
    assert usage.days == ()
    assert usage.recent == ()
    assert usage.handled_today is None
    assert usage.kept_today is None
    assert usage.tested_at == {}
    assert not (tmp_path / "delegation.sqlite").exists()


def test_a_day_with_runs_and_no_row_shows_no_figure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """U3: the runs are counted; nothing is computed here (in UTC, where the stored
    row is the day; any other zone sums its own days from the records, fixer f9)."""
    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    try:
        _a_day_with_runs_and_no_row(tmp_path)
    finally:
        monkeypatch.undo()
        time.tzset()


def _a_day_with_runs_and_no_row(tmp_path: Path) -> None:
    db = tmp_path / "delegation.sqlite"
    _seed_events(db)
    today = _read(db).days[-1]
    assert today.tasks == 2
    assert today.tokens is None
    assert today.spent_usd is None
    assert today.saved_usd is None
    assert today.by_model == ()


def test_saved_tests_give_the_time_and_the_answer_time(tmp_path: Path) -> None:
    """U5."""
    when = datetime(2026, 9, 28, 9, 12, tzinfo=UTC)
    saved = tmp_path / "model_tests.json"
    saved.write_text(
        json.dumps(
            {
                "openrouter": {
                    "provider": "openrouter",
                    "status": "passed",
                    "tested_at": when.isoformat(),
                    "model": "some/model",
                    "duration_ms": 1200,
                },
                "connection:x": [
                    {
                        "provider": "local",
                        "status": "passed",
                        "tested_at": when.isoformat(),
                        "model": "qwen",
                    }
                ],
            }
        )
    )
    usage = _read(tmp_path / "delegation.sqlite", saved)
    assert usage.tested_at["openrouter"] == when
    hosted = usage.tests["openrouter\tsome/model"]
    assert (hosted.tested_at, hosted.duration_ms) == (when, 1200)
    assert usage.tests["local\tqwen"].duration_ms is None


def test_recent_tasks_are_newest_first_with_their_first_line(tmp_path: Path) -> None:
    """The Delegation page's last five."""
    from omnimarket.projection.sqlite_database import SqliteDatabaseAdapter

    db = tmp_path / "delegation.sqlite"
    store = SqliteDatabaseAdapter(db)
    for n in range(7):
        store.upsert(
            "delegation_events",
            "correlation_id",
            {
                "correlation_id": f"c{n}",
                "tenant_id": "t",
                "created_at": (AS_OF - timedelta(hours=7 - n)).isoformat(),
                "model_name": "m",
                "task_type": "",
                "prompt_text": f"task {n}\nmore",
                "response_text": "ok",
            },
        )
    recent = _read(db).recent
    assert [t.title for t in recent] == [f"task {n}" for n in (6, 5, 4, 3, 2)]
    assert recent[0].saved_usd is None
