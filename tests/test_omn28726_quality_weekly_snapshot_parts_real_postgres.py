# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28726 on real Postgres: the writer publishes the weekly view it reads in parts.

The row comes from the real weekly view through the runtime's own writer class,
so the driver's types (a UUID tenant, a timestamp, JSONB as text) are the ones
split and published. Only the producer is stood in for. The database is the one
INTEGRATION_POSTGRES_* names; with none reachable the fixture skips, so a skip
proves nothing.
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
from omnibase_infra.runtime.observability import get_projection_apply_counters
from omnibase_infra.runtime.observability.projection_apply_counters import (
    reset_projection_apply_counters_for_test,
)

from omnimarket.models.model_message_meta import MessageMeta
from omnimarket.nodes.node_projection_delegation.handlers.handler_runtime_writer import (
    HandlerCloudRunPrompt,
)
from omnimarket.projection.snapshot_publisher import SnapshotPayloadTooLargeError
from tests.test_omn18139_real_postgres_tenant_guc_representation import (
    _TENANT_UUID,
    _rls_bound_runner,
)

_WEEKLY = "onex.snapshot.projection.delegation.quality-weekly.v1"
_META = MessageMeta(partition=0, offset=1, fallback_id="evt-1", topic="source")
_WEEKS = 6


async def _publish_weekly(db: Any) -> list[tuple[bytes, dict[str, Any], int]]:
    """The key, row and record size of each weekly record handed to the producer."""
    writer: Any = HandlerCloudRunPrompt(publish_fn=AsyncMock())
    writer._db = db
    # Only the weekly view: the lowered limit would refuse its neighbours too.
    writer._aggregate_exposures = tuple(
        e for e in writer._aggregate_exposures if e.topic == _WEEKLY
    )
    producer = AsyncMock()
    writer._producer = producer
    await writer._publish_aggregate_snapshots(_META, tenant=_TENANT_UUID)
    return [
        (
            call.kwargs["key"],
            json.loads(call.kwargs["value"])["row"],
            DefaultRecordBatchBuilder.estimate_size_in_bytes(
                call.kwargs["key"], call.kwargs["value"], call.kwargs["headers"]
            ),
        )
        for call in producer.send_and_wait.await_args_list
    ]


@pytest.mark.integration
def test_the_weekly_view_goes_out_one_record_per_week(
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

            records = await _publish_weekly(runner._db)
            assert len({key for key, _, _ in records}) == len(records) == _WEEKS
            assert all(len(row["cells"]) == 1 for _, row, _ in records)
            assert all(
                row["cells"][0]["week_start"] == row["week_start"]
                for _, row, _ in records
            )
            assert sum(row["total_runs"] for _, row, _ in records) == _WEEKS

            # A limit that the largest part just fits: every week still goes out,
            # though all of them together are several times over it.
            limit = max(size for _, _, size in records) + 64
            assert sum(size for _, _, size in records) > 3 * limit
            monkeypatch.setenv("KAFKA_MAX_REQUEST_SIZE", str(limit))
            bounded = await _publish_weekly(runner._db)
            assert [key for key, _, _ in bounded] == [key for key, _, _ in records]

            # Under no usable limit nothing goes out; the failed pass reads the
            # database's own time and is counted against the topic.
            monkeypatch.setenv("KAFKA_MAX_REQUEST_SIZE", "64")
            reset_projection_apply_counters_for_test()
            with pytest.raises(SnapshotPayloadTooLargeError):
                await _publish_weekly(runner._db)
            (delta,) = get_projection_apply_counters().close_window()
            assert delta.topic == _WEEKLY
            assert delta.deltas_dropped_total == 1

    asyncio.run(_run())
