# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27474 AC41: real-Postgres proof that live_events stores no prompt or answer text.

The unit tests (node_projection_live_events/tests/test_live_events_no_prompt_text_omn27474.py)
prove ``ModelLiveEvent.from_raw`` drops the text. This drives the REAL runtime write
(``HandlerLiveEventsProjectionRunner.project_event``, the parameterised INSERT the
deployed writer runs) against a real Postgres table built by the node's own migration,
and reads the stored row back: the payload and summary columns hold no prompt or
answer, the payload is still valid JSON text, and the operational facts are kept.

Harness pattern mirrors tests/test_omn15909_real_postgres_projection_write_path_gate.py:
SKIPS (never ERRORs) without a reachable database, and provisions its own throwaway
schema so runs never collide.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any
from urllib.parse import quote, quote_plus
from uuid import uuid4

import asyncpg
import pytest

from omnimarket.adapters.asyncpg_adapter import AsyncpgAdapter
from omnimarket.nodes.node_projection_live_events.handlers.handler_live_events import (
    HandlerLiveEventsProjectionRunner,
)
from omnimarket.nodes.node_projection_live_events.handlers.handler_runtime_writer import (
    LiveEventsProjectionWriter,
)
from omnimarket.projection.runner import MessageMeta
from tests.helpers.isolated_schema_sql import for_isolated_schema

_MIGRATION = (
    Path(__file__).resolve().parents[1]
    / "src"
    / "omnimarket"
    / "nodes"
    / "node_projection_live_events"
    / "migrations"
    / "0000_create_live_events.sql"
)
_SECRET = "ACME-PRIVATE-4471"


def _dsn(schema: str | None = None) -> str | None:
    password = os.environ.get(
        "INTEGRATION_POSTGRES_PASSWORD", os.environ.get("POSTGRES_PASSWORD", "")
    )
    if not password:
        return None
    host = os.environ.get("INTEGRATION_POSTGRES_HOST", "localhost")
    port = os.environ.get("INTEGRATION_POSTGRES_PORT", "5432")
    user = os.environ.get("INTEGRATION_POSTGRES_USER", "postgres")
    db = os.environ.get("INTEGRATION_POSTGRES_DB", "omnibase_infra")
    base = f"postgresql://{quote_plus(user)}:{quote_plus(password)}@{host}:{port}/{db}"
    if schema is None:
        return base
    return f"{base}?options={quote(f'-c search_path={schema},public')}"


@pytest.mark.integration
@pytest.mark.asyncio
async def test_a_delegation_request_and_answer_store_no_text_in_real_postgres() -> None:
    admin_dsn = _dsn()
    if admin_dsn is None:
        pytest.skip("POSTGRES_PASSWORD not set -- skipping live_events real-DB proof")
    admin: asyncpg.Connection | None = None
    try:
        admin = await asyncpg.connect(admin_dsn)
    except (
        OSError,
        asyncpg.PostgresError,
    ) as exc:
        pytest.skip(f"no reachable Postgres for live_events real-DB proof: {exc}")

    assert admin is not None
    schema = f"omn27474_live_{uuid4().hex[:10]}"
    adapter: AsyncpgAdapter | None = None
    try:
        await admin.execute(f"CREATE SCHEMA {schema}")
        await admin.execute(f"SET search_path TO {schema}, public")
        await admin.execute(for_isolated_schema(_MIGRATION.read_text("utf-8")))

        runner = HandlerLiveEventsProjectionRunner()
        runner._table_live_events = f"{schema}.live_events"
        runner._snapshot_exposure = None  # no bus in this proof
        adapter = AsyncpgAdapter(dsn=_dsn(schema))
        await adapter.connect()
        runner._db = adapter

        cid = str(uuid4())
        events: list[tuple[str, dict[str, Any]]] = [
            (
                "onex.cmd.omnibase-infra.delegation-request.v1",
                {
                    "correlation_id": cid,
                    "prompt": f"Summarise {_SECRET}",
                    "task_type": "document",
                    "context_pack": f"Context for {_SECRET}",
                    "task_description": f"Summarise {_SECRET}",
                    "emitted_at": "2026-12-22T15:41:02Z",
                },
            ),
            (
                "onex.evt.omnibase-infra.inference-response.v1",
                {
                    "correlation_id": cid,
                    "content": f"{_SECRET} approved",
                    "model_used": "example-vendor/model",
                    "latency_ms": 6479,
                    "emitted_at": "2026-12-22T15:41:09Z",
                },
            ),
        ]
        # OMN-18925: a refused call's run step, as the runtime writer hands it on.
        step_topic = "onex.evt.omnimarket.delegation-run-step.v1"
        step = {"correlation_id": cid, "reason": f"refused | provider said: {_SECRET}"}
        writer = LiveEventsProjectionWriter.__new__(LiveEventsProjectionWriter)
        events.append((step_topic, writer.event_payload(step)))
        for offset, (topic, data) in enumerate(events):
            await runner.project_event(
                topic, data, MessageMeta(partition=0, offset=offset, fallback_id=cid)
            )

        rows = await admin.fetch(
            f"SELECT topic, summary, payload, correlation_id FROM {schema}.live_events "
            "WHERE correlation_id = $1 ORDER BY topic",
            cid,
        )
        assert len(rows) == 3, rows
        for row in rows:
            assert _SECRET not in row["payload"], row["topic"]
            assert _SECRET not in row["summary"], row["topic"]
            stored = json.loads(row["payload"])
            assert stored["correlation_id"] == cid
        by_topic = {row["topic"]: json.loads(row["payload"]) for row in rows}
        assert (
            by_topic["onex.cmd.omnibase-infra.delegation-request.v1"]["task_type"]
            == "document"
        )
        assert (
            by_topic["onex.evt.omnibase-infra.inference-response.v1"]["latency_ms"]
            == 6479
        )
    finally:
        if adapter is not None:
            await adapter.close()
        await admin.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
        await admin.close()
