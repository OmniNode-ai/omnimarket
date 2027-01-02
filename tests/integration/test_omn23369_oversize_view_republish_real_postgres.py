# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""OMN-23369 on real Postgres: a planted large table makes one view too big to publish.

The weekly quality view returns one row per tenant holding every week, task type
and model. Past the producer's record bound that row cannot be published, and a
tenant left dirty for it had all of its views read again once per interval with
no write. WHICH DATABASE: the OMN-21970 module's postgres fixture: CI's
PostgreSQL 16 when INTEGRATION_POSTGRES_PASSWORD is set, otherwise an owned
localhost-only container.
"""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock
from uuid import UUID

import pytest

from omnimarket.models.model_message_meta import MessageMeta
from omnimarket.nodes.node_projection_delegation.handlers.handler_runtime_writer import (
    DelegationProjectionWriter,
)
from tests.test_omn21970_daily_and_cursor_real_postgres import (
    _Postgres,
    _provisioned,
)
from tests.test_omn21970_daily_and_cursor_real_postgres import postgres as postgres

_TENANT = UUID("0af28cd0-0654-42e0-a050-358ee8240940")
_WEEKLY = "onex.snapshot.projection.delegation.quality-weekly.v1"
# 52 weeks by 120 task type and model pairs: the largest aggregate row is the
# weekly one. Its view bounds it below the producer's limit, so this test sets a
# limit that only the weekly row is over.
_LIMIT_BYTES = 150_000
_PLANT = """
INSERT INTO delegation_events
    (correlation_id, tenant_id, task_type, delegated_to, model_name,
     data_source, terminal_ok, attempt_history, created_at, written_at)
SELECT
    'planted-' || g, $1, 'task-' || (g % 12), 'model-' || (g % 40),
    'model-' || (g % 40), 'real', true,
    jsonb_build_array(jsonb_build_object(
        'model_id', 'model-' || (g % 40),
        'attempt_kind', 'first_try',
        'quality_gate_passed', true)),
    now() - make_interval(weeks => g % 52),
    now() - make_interval(weeks => g % 52)
FROM generate_series(1, 31200) AS g
"""


class _Producer:
    def __init__(self) -> None:
        self.sent: list[str] = []

    async def send_and_wait(self, topic: str, **kwargs: Any) -> None:
        self.sent.append(topic)


class _Db:
    """The runner's database, on the throwaway schema; counts the view reads."""

    def __init__(self, conn: Any) -> None:
        self.conn = conn
        self.reads = 0

    async def execute(
        self, sql: str, *args: Any, **kwargs: Any
    ) -> list[dict[str, Any]]:
        self.reads += 1
        return [dict(row) for row in await self.conn.fetch(sql, *args)]


@pytest.mark.integration
@pytest.mark.asyncio
async def test_a_planted_large_table_reads_each_view_once(
    postgres: _Postgres, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("KAFKA_MAX_REQUEST_SIZE", str(_LIMIT_BYTES))
    async with _provisioned(postgres) as (admin, _schema):
        await admin.execute(_PLANT, _TENANT)
        size = await admin.fetchval(
            "SELECT octet_length(cells::text) FROM "
            "projection_delegation_quality_weekly WHERE tenant_id = $1",
            _TENANT,
        )
        assert size > _LIMIT_BYTES, f"the planted weekly row is only {size:,} bytes"

        runner: Any = DelegationProjectionWriter.runner_type(publish_fn=AsyncMock())
        runner._db = db = _Db(admin)
        runner._producer = producer = _Producer()
        runner._coalescer.window_s = 0.05
        views = len(runner._aggregate_exposures)

        meta = MessageMeta(topic="t", partition=0, offset=0, fallback_id="planted")
        runner._coalescer.mark_dirty(meta, tenant=str(_TENANT))
        # The flush ends once nothing is dirty; a tenant retried for good never does.
        await asyncio.wait_for(runner._coalescer._task, timeout=60)

        assert db.reads == views
        assert len(producer.sent) == views - 1
        assert not any(_WEEKLY in topic for topic in producer.sent)
