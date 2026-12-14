# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A failed terminal's row carries its envelope event time on real Postgres.

Runs on the disposable lane the verdict/terminal ordering proof provisions
(INTEGRATION_POSTGRES_* connection settings). A failed delegate-skill terminal
with no payload timestamp and the runtime-kernel's injected
``_envelope_timestamp`` must land with ``timestamp`` equal to that envelope
time, never the write time; the same terminal with no time at all writes no row.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from uuid import uuid4

import asyncpg
import pytest

from omnimarket.adapters.asyncpg_adapter import AsyncpgAdapter
from omnimarket.models.delegation.wire.model_delegate_skill_response import (
    ModelDelegateSkillResponse,
)
from omnimarket.nodes.node_projection_delegation.handlers.handler_delegation import (
    DelegationProjectionRunner,
)
from omnimarket.projection.runner import MessageMeta
from tests.test_omn18565_ordering_independent_verdict_terminal_rls import (
    _fetch_row,
    _Lane,
    _provision,
    _row_count,
)

_ENVELOPE_TIME = datetime(2026, 12, 12, 0, 6, 44, tzinfo=UTC)


async def _capture(topic: str, value: bytes) -> None:
    """Capture-only publisher: the proof concerns the durable writer."""


@pytest.fixture(scope="module")
def postgres_lane() -> Iterator[_Lane]:
    yield from _provision(apply_migration_under_test=True)


@pytest.mark.integration
async def test_failed_terminal_row_timestamp_is_the_envelope_time(
    postgres_lane: _Lane,
) -> None:
    lane = postgres_lane
    tenant = uuid4()
    slug = f"declared-{tenant.hex[:12]}"
    with lane.admin.cursor() as cur:
        cur.execute(
            "INSERT INTO tenant_registry_mirror "
            "(tenant_slug, tenant_uuid, status) VALUES (%s, %s::uuid, 'active')",
            (slug, str(tenant)),
        )
        cur.execute("SELECT current_schema()")
        schema = cur.fetchone()[0]
    pool = await asyncpg.create_pool(
        lane.writer_dsn.split("?")[0],
        min_size=1,
        max_size=2,
        server_settings={"search_path": f"{schema},public"},
    )
    adapter = AsyncpgAdapter(dsn=lane.writer_dsn)
    adapter._pool = pool
    runner = DelegationProjectionRunner(publish_fn=_capture)
    runner._db = adapter
    topic = runner._topic_delegate_skill_failed

    def failed(correlation: str) -> dict[str, object]:
        # Derived from the producer's response model; it names no time field.
        wire = ModelDelegateSkillResponse(
            status="failed",
            correlation_id=correlation,
            task_type="summarization",
            error_message="queue_budget_exhausted",
        ).model_dump(mode="json", exclude_none=True)
        return {**wire, "tenant_id": slug}

    timed, untimed = str(uuid4()), str(uuid4())
    try:
        payload = failed(timed) | {"_envelope_timestamp": _ENVELOPE_TIME.isoformat()}
        meta = MessageMeta(partition=0, offset=1, fallback_id=timed)
        assert await runner.project_event(topic, payload, meta) is True
        assert _row_count(lane.admin, timed) == 1
        row = _fetch_row(lane.admin, timed)
        assert row is not None
        assert row["timestamp"] == _ENVELOPE_TIME

        meta = MessageMeta(partition=0, offset=2, fallback_id=untimed)
        assert await runner.project_event(topic, failed(untimed), meta) is True
        assert _row_count(lane.admin, untimed) == 0
    finally:
        await pool.close()
