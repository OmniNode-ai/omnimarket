# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The seven day windowed read answers in under two seconds per exposure (OMN-27729).

Exemplar: ``test_omn24562_windowed_read_every_exposure_real_postgres``. That walk
proves every exposure answers the 1d, 7d and 30d read; it never times one. This
module seeds a text-freshness exposure (``metering_summary.as_of``) with a
history far larger than the window and times the 7d read through the real store
path, which also makes the ``undated_rows`` count the page carries.
"""

from __future__ import annotations

import time

import asyncpg
import pytest

from omnimarket.projection.read_page import read_projection_page
from omnimarket.projection.table_reader import TableRowSource
from tests.test_omn21970_daily_and_cursor_real_postgres import _Postgres
from tests.test_omn21970_daily_and_cursor_real_postgres import postgres as postgres
from tests.test_omn24562_windowed_read_every_exposure_real_postgres import (
    _EXPOSURES,
    _TENANT,
    _provisioned,
)

pytestmark = pytest.mark.integration

_BUDGET_SECONDS = 2.0
_HISTORY_ROWS = 400_000
_NODE = "node_projection_metering_summary"

_SEED_SQL = """
INSERT INTO {schema}.metering_summary (
    tenant_id, window_kind, window_start, window_end, as_of, baseline_model,
    baseline_state, runs_total, runs_measured, runs_unknown_tokens,
    runs_unknown_spend, tokens_in, tokens_out, summary_json)
SELECT $1, 'day', to_char(t, 'YYYY-MM-DD"T"HH24:MI:SS"Z"'),
       to_char(t, 'YYYY-MM-DD"T"HH24:MI:SS"Z"'),
       to_char(t, 'YYYY-MM-DD"T"HH24:MI:SS"Z"'),
       'm' || (g % 50), 'resolved', 1, 1, 0, 0, 1, 1, '{{}}'
FROM (SELECT g, now() - (g * interval '2 minutes') AS t
      FROM generate_series(1, {rows}) AS g) s(g, t)
"""


@pytest.mark.asyncio
async def test_seven_day_windowed_read_of_a_text_freshness_exposure_is_under_two_seconds(
    postgres: _Postgres,
) -> None:
    cfg = _EXPOSURES[_NODE][0]
    async with _provisioned(postgres, _NODE, (cfg.table,)) as schema:
        admin = await asyncpg.connect(**postgres.connect_kwargs())
        try:
            await admin.execute(
                _SEED_SQL.format(schema=schema, rows=_HISTORY_ROWS), _TENANT
            )
            await admin.execute(f"ANALYZE {schema}.{cfg.table}")
        finally:
            await admin.close()
        scoped = cfg.model_copy(update={"relation_schema": schema, "bus_backed": True})
        source = TableRowSource.for_database_url(postgres.dsn(schema))
        try:
            started = time.perf_counter()
            page = await read_projection_page(
                cfg.topic,
                topic_map={cfg.topic: scoped},
                source=source,
                tenant=_TENANT,
                window="7d",
            )
            elapsed = time.perf_counter() - started
        finally:
            await source.close()
    assert page.status_code == 200, page.body
    assert elapsed < _BUDGET_SECONDS, (cfg.topic, round(elapsed, 2))
