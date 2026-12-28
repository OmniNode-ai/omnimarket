# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""OMN-18925: verify that the weekly delegation-quality view serves at most
the newest 8 ISO weeks and stays under the 1048576-byte bus message bound."""

from __future__ import annotations

import json
from collections import Counter
from datetime import datetime, timedelta
from typing import Any

import pytest

from tests.projection.test_omn26623_delegation_quality_weekly import _recorded
from tests.test_omn21970_daily_and_cursor_real_postgres import (
    _Postgres,
    _provisioned,
)
from tests.test_omn21970_daily_and_cursor_real_postgres import postgres as postgres
from tests.test_omn26623_delegation_quality_weekly_real_postgres import (
    _TENANT,
    _insert,
    _postgres_cells,
)

pytestmark = pytest.mark.integration


def _make_row_for_week(base_row: dict[str, Any], week_offset: int) -> dict[str, Any]:
    """Create a copy of base_row with created_at shifted by week_offset weeks."""
    row = json.loads(json.dumps(base_row))
    base_dt = datetime.fromisoformat(base_row["created_at"])
    new_dt = base_dt + timedelta(weeks=week_offset)
    row["created_at"] = new_dt.isoformat()
    row["correlation_id"] = base_row["correlation_id"] + f"-wk{week_offset}"
    return row


@pytest.mark.asyncio
async def test_only_the_newest_eight_weeks_are_served(
    postgres: _Postgres,
) -> None:
    """Insert rows for 12 consecutive weeks; only the newest 8 should be served."""
    rows = _recorded()
    base_row = next(r for r in rows if r["attempt_history"])

    async with _provisioned(postgres) as (admin, schema):
        for week_offset in range(12):
            await _insert(admin, _make_row_for_week(base_row, week_offset))
        cells = await _postgres_cells(postgres, schema)
    iso_weeks = {cell["iso_week"] for cell in cells}
    base_dt = datetime.fromisoformat(base_row["created_at"])
    expected = {
        f"{d.isocalendar()[0]:04d}-W{d.isocalendar()[1]:02d}"
        for d in (base_dt + timedelta(weeks=offset) for offset in range(4, 12))
    }
    assert iso_weeks == expected
    assert len(iso_weeks) == 8
    assert sum(cell["runs"] for cell in cells) == 8


@pytest.mark.asyncio
async def test_a_large_history_is_served_under_the_message_bound(
    postgres: _Postgres,
) -> None:
    """Insert 4800 rows (8 weeks x 600 model_ids); assert message < 1MB."""
    rows = _recorded()
    base_row = next(r for r in rows if r["attempt_history"])

    base_dt = datetime.fromisoformat(base_row["created_at"])
    newest_dt = base_dt + timedelta(weeks=7)
    oldest_dt = base_dt
    newest = f"{newest_dt.isocalendar()[0]:04d}-W{newest_dt.isocalendar()[1]:02d}"
    oldest = f"{oldest_dt.isocalendar()[0]:04d}-W{oldest_dt.isocalendar()[1]:02d}"

    async with _provisioned(postgres) as (admin, schema):
        await admin.execute(
            "INSERT INTO delegation_events "
            "(correlation_id, tenant_id, task_type, delegated_to, model_name, "
            "terminal_ok, terminal_failure_cause, data_source, attempt_history, "
            "created_at, written_at) "
            "SELECT $1 || '-w' || w || '-m' || m, $2, $3, "
            "'model-' || lpad(m::text, 4, '0'), 'model-' || lpad(m::text, 4, '0'), "
            "$4::boolean, $5, $6, "
            "jsonb_set($7::jsonb, '{0,model_id}', to_jsonb('model-' || lpad(m::text, 4, '0'))), "
            "$8::timestamptz + make_interval(weeks => w), $8::timestamptz + make_interval(weeks => w) "
            "FROM generate_series(0, 7) AS w, generate_series(0, 599) AS m",
            base_row["correlation_id"],
            _TENANT,
            base_row["task_type"],
            None if base_row["terminal_ok"] is None else bool(base_row["terminal_ok"]),
            base_row["terminal_failure_cause"],
            base_row["data_source"],
            json.dumps(base_row["attempt_history"]),
            base_dt,
        )
        cells = await _postgres_cells(postgres, schema)
    assert len(cells) > 0
    encoded = json.dumps(cells).encode()
    assert len(encoded) < 1048576
    week_counts = Counter(cell["iso_week"] for cell in cells)
    for week, count in week_counts.items():
        assert count == 600, f"Week {week} has {count} cells, expected 600"
    assert newest in week_counts
    assert oldest not in week_counts
