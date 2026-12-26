# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26056: a usage writer refused for privilege says which role and database its own connection is.

The writer runs against a real database made for the test, with every migration but the fenced row-level security
step applied to ``public``, on a connection that has taken a role that holds no grant on the two tables. The case
connects through the INTEGRATION_POSTGRES_* settings and skips without a reachable server, so a skip proves nothing.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from types import SimpleNamespace

import asyncpg
import pytest

from omnimarket.nodes.node_projection_usage_by_model_day.handlers.handler_usage_by_model_day_writer import (
    UsageByModelDayProjectionWriter,
)
from omnimarket.projection.runner import MessageMeta
from tests.test_omn19978_usage_by_model_day_real_postgres import _connect_or_skip
from tests.test_omn26056_usage_writer_grant import _unfenced

_TOPIC = "onex.evt.omniintelligence.llm-call-completed.v1"


@pytest.mark.integration
async def test_real_postgres_a_refused_writer_logs_its_role_database_and_privileges(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    admin = await _connect_or_skip()
    suffix = uuid.uuid4().hex[:8]
    database, role = f"omn26056_refused_{suffix}", f"omn26056_no_grant_{suffix}"
    conn: asyncpg.Connection | None = None
    try:
        await admin.execute(f"CREATE DATABASE {database}")
        await admin.execute(f"CREATE ROLE {role} NOLOGIN NOSUPERUSER NOBYPASSRLS")
        monkeypatch.setenv("INTEGRATION_POSTGRES_DB", database)
        conn = await _connect_or_skip()
        if not await conn.fetchval(
            "SELECT 1 FROM pg_roles WHERE rolname = 'tenant_projection_writer'"
        ):
            await conn.execute(
                "CREATE ROLE tenant_projection_writer NOLOGIN NOBYPASSRLS"
            )
        for migration in _unfenced():
            await conn.execute(migration.read_text(encoding="utf-8"))
        await conn.execute(f"SET ROLE {role}")

        @asynccontextmanager
        async def acquire() -> AsyncIterator[asyncpg.Connection]:
            yield conn

        writer = UsageByModelDayProjectionWriter()
        monkeypatch.setattr(
            writer, "_db", SimpleNamespace(pool=SimpleNamespace(acquire=acquire))
        )
        with (
            caplog.at_level(logging.ERROR),
            pytest.raises(asyncpg.InsufficientPrivilegeError),
        ):
            await writer.project_event(
                _TOPIC,
                {
                    "call_id": "omn26056-refused-1",
                    "model_name": "Beam-1.0-501B-A23B",
                    "tenant_id": "t",
                    "timestamp": "2026-12-24T12:00:00Z",
                    "prompt_tokens": 3,
                    "completion_tokens": 5,
                    "estimated_cost_usd": 0.0,
                    "usage_source": "measured",
                },
                MessageMeta(partition=0, offset=0, fallback_id="f", topic=_TOPIC),
            )
        lines = [
            r.getMessage()
            for r in caplog.records
            if "refused for privilege" in r.getMessage()
        ]
        assert lines == [
            f"usage writer refused for privilege: current_user={role} current_database={database}; "
            "has_table_privilege(public.usage_by_model_day_calls): SELECT=False INSERT=False UPDATE=False; "
            "has_table_privilege(public.usage_by_model_day): SELECT=False INSERT=False UPDATE=False"
        ]
        assert "postgresql://" not in caplog.text
    finally:
        if conn is not None:
            await conn.close()
        await admin.execute(f"DROP DATABASE IF EXISTS {database} WITH (FORCE)")
        await admin.execute(f"DROP ROLE IF EXISTS {role}")
        await admin.close()
