# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26623 on real Postgres: the writer keeps the weekly row it reads within the limit.

The row comes from the real weekly view through the runtime's own writer class,
so the driver's types (a UUID tenant, a timestamp, JSONB as text) are the ones
measured and published. Only the producer is stood in for. The database is the
one INTEGRATION_POSTGRES_* names; with none reachable the fixture skips, so a
skip proves nothing.
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from aiokafka.record.default_records import DefaultRecordBatchBuilder

from omnimarket.models.model_message_meta import MessageMeta
from omnimarket.nodes.node_projection_delegation.handlers.handler_runtime_writer import (
    HandlerCloudRunPrompt,
)
from tests.test_omn18139_real_postgres_tenant_guc_representation import (
    _TENANT_UUID,
    _rls_bound_runner,
)

_WEEKLY = "onex.snapshot.projection.delegation.quality-weekly.v1"
_META = MessageMeta(partition=0, offset=1, fallback_id="evt-1", topic="source")
_WEEKS = 6


async def _publish_weekly(db: Any) -> tuple[dict[str, Any], int]:
    """The published weekly row and the size of its record."""
    writer: Any = HandlerCloudRunPrompt(publish_fn=AsyncMock())
    writer._db = db
    # Only the weekly view: the lowered limit would refuse its neighbours too.
    writer._aggregate_exposures = tuple(
        e for e in writer._aggregate_exposures if e.topic == _WEEKLY
    )
    producer = AsyncMock()
    writer._producer = producer
    await writer._publish_aggregate_snapshots(_META, tenant=_TENANT_UUID)
    (call,) = [
        c for c in producer.send_and_wait.await_args_list if c.args[0].endswith(_WEEKLY)
    ]
    size = DefaultRecordBatchBuilder.estimate_size_in_bytes(
        call.kwargs["key"], call.kwargs["value"], call.kwargs["headers"]
    )
    return json.loads(call.kwargs["value"])["row"], size


@pytest.mark.integration
def test_a_row_over_the_declared_limit_keeps_its_newest_whole_weeks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("KAFKA_MAX_REQUEST_SIZE", raising=False)

    async def _run() -> None:
        async with _rls_bound_runner() as (runner, admin, _schema):
            first = datetime(2026, 9, 2, tzinfo=UTC)
            for week in range(_WEEKS):
                await admin.execute(
                    "INSERT INTO delegation_events (correlation_id, created_at, "
                    "timestamp, task_type, delegated_to, tenant_id, terminal_ok, "
                    "attempt_history) "
                    "VALUES ($1, $2, $2, 'code-review', 'm', $3::uuid, TRUE, "
                    "$4::jsonb)",
                    str(uuid4()),
                    first + timedelta(weeks=week),
                    _TENANT_UUID,
                    json.dumps(
                        [
                            {
                                "attempt_kind": "first_try",
                                "model_id": "m",
                                "quality_gate_passed": True,
                                "failure_class": None,
                            }
                        ]
                    ),
                )

            whole, size = await _publish_weekly(runner._db)
            assert len(whole["cells"]) == _WEEKS
            assert whole["total_runs"] == _WEEKS

            # One byte under the whole record: exactly the oldest week has to go.
            monkeypatch.setenv("KAFKA_MAX_REQUEST_SIZE", str(size - 1))
            bounded, bounded_size = await _publish_weekly(runner._db)

            assert bounded_size < size
            assert bounded["cells"] == whole["cells"][: _WEEKS - 1]
            assert bounded["total_runs"] == _WEEKS - 1
            assert bounded["tenant_id"] == whole["tenant_id"]

    asyncio.run(_run())
