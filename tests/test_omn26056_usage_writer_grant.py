# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26056: the usage writer can write on a database where 0001 is fenced.

omnibase_infra's migration runners fence node_projection_usage_by_model_day 0001 (it forces row-level security, so its
release waits for an operator ruling). 0001 was also the only file that granted tenant_projection_writer SELECT, INSERT
and UPDATE on the two usage tables, so on a fenced database the writer was refused on its first statement ("permission
denied for table usage_by_model_day_calls"), no row was stored and the Usage page's model breakdown stayed empty.

Failure modes:
R1  no migration outside the fenced file grants the writer what its statements need;
R2  the grant file also enables or forces row-level security, which would carry the fenced step past the fence;
R3  on real Postgres, with every migration but the fenced one applied, a write as tenant_projection_writer is refused.

The real-Postgres case connects through the INTEGRATION_POSTGRES_* DSN and skips without a reachable server, so a skip
there proves nothing.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from omnimarket.nodes.node_projection_usage_by_model_day.handlers.handler_projection_usage_by_model_day import (
    HandlerProjectionUsageByModelDay,
)
from omnimarket.nodes.node_projection_usage_by_model_day.handlers.handler_usage_by_model_day_writer import (
    write_usage_call,
)
from omnimarket.nodes.node_projection_usage_by_model_day.models import (
    ModelUsageCallEvent,
)
from tests.test_omn19978_usage_by_model_day_real_postgres import _connect_or_skip

_MIGRATION_DIR = (
    Path(__file__).resolve().parents[1]
    / "src/omnimarket/nodes/node_projection_usage_by_model_day/migrations"
)
_FENCED = "0001_grant_usage_by_model_day.sql"
# The contract step of OMN-21161 is applied lane by lane on its own trigger; the writer must work before it.
_HELD_BACK = "0005_usage_by_model_day_tier_key.sql"
_SCHEMA = "omn26056_usage_writer_grant_test"
_ROLE = "tenant_projection_writer"


def _unfenced() -> list[Path]:
    return sorted(
        path
        for path in _MIGRATION_DIR.glob("*.sql")
        if path.name not in (_FENCED, _HELD_BACK)
    )


def _statements(path: Path) -> list[str]:
    bare = re.sub(r"--[^\n]*", "", path.read_text(encoding="utf-8"))
    return [" ".join(statement.split()) for statement in bare.split(";")]


def test_an_unfenced_migration_grants_the_writer_what_its_statements_need() -> None:
    statements = [s for path in _unfenced() for s in _statements(path)]
    assert (
        "GRANT SELECT, INSERT, UPDATE ON public.usage_by_model_day_calls, "
        f"public.usage_by_model_day TO {_ROLE}"
    ) in statements
    assert (
        "GRANT USAGE ON SEQUENCE public.usage_by_model_day_projection_cursor_seq "
        f"TO {_ROLE}"
    ) in statements


def test_no_unfenced_migration_switches_row_level_security_on() -> None:
    for path in _unfenced():
        assert not [s for s in _statements(path) if "ROW LEVEL SECURITY" in s], path


@pytest.mark.integration
async def test_real_postgres_the_writer_stores_a_call_with_0001_fenced() -> None:
    conn = await _connect_or_skip()
    try:
        await conn.execute(f"DROP SCHEMA IF EXISTS {_SCHEMA} CASCADE")
        await conn.execute(f"CREATE SCHEMA {_SCHEMA}")
        if not await conn.fetchval("SELECT 1 FROM pg_roles WHERE rolname = $1", _ROLE):
            await conn.execute(f"CREATE ROLE {_ROLE} NOLOGIN NOBYPASSRLS")
        for migration in _unfenced():
            await conn.execute(
                migration.read_text(encoding="utf-8").replace("public.", f"{_SCHEMA}.")
            )
        # The throwaway schema stands in for public, where the role already has USAGE on a lane.
        await conn.execute(f"GRANT USAGE ON SCHEMA {_SCHEMA} TO {_ROLE}")
        delta = HandlerProjectionUsageByModelDay().handle(
            ModelUsageCallEvent.model_validate(
                {
                    "call_id": "omn26056-1",
                    "model_name": "Beam-1.0-501B-A23B",
                    "tenant_id": "t",
                    "timestamp": "2026-12-24T12:00:00Z",
                    "prompt_tokens": 3,
                    "completion_tokens": 5,
                    "estimated_cost_usd": 0.0,
                    "usage_source": "measured",
                }
            )
        )
        await conn.execute(f"SET ROLE {_ROLE}")
        try:
            async with conn.transaction():
                written = await write_usage_call(conn, delta, schema=_SCHEMA)
        finally:
            await conn.execute("RESET ROLE")
        assert written is not None
        assert (
            await conn.fetchval(
                f"SELECT input_tokens + output_tokens FROM {_SCHEMA}.usage_by_model_day"
            )
            == 8
        )
    finally:
        await conn.execute(f"DROP SCHEMA IF EXISTS {_SCHEMA} CASCADE")
        await conn.close()
