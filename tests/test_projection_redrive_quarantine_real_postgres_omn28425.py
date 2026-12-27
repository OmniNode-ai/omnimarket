# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28425: the quarantine replay against real Postgres.

The two writers' own migrations are applied to a throwaway database, then the
replay runs twice through the real writers and their database adapter. The
first run has no criterion-verdict table (the step a lane can be missing), so
the write is refused and counted; the second applies it and replays. Reached
with the INTEGRATION_POSTGRES_* settings, and skipped without a server.
"""

from __future__ import annotations

import os
import re
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock
from urllib.parse import quote_plus
from uuid import uuid4

import asyncpg
import pytest

from omnimarket.adapters.asyncpg_adapter import AsyncpgAdapter
from omnimarket.nodes.node_projection_dlq_redrive_effect.handlers._quarantine_boundary import (
    ContractProjection,
)
from omnimarket.nodes.node_projection_dlq_redrive_effect.handlers.handler_projection_dlq_redrive import (
    HandlerProjectionDlqRedrive,
)
from omnimarket.nodes.node_projection_dlq_redrive_effect.models import (
    ModelProjectionDlqRedriveRequest,
    ModelQuarantineReplayReport,
)
from tests.test_projection_redrive_quarantine_omn28425 import (
    CALLS,
    CRITERIA,
    DOD,
    RUNS,
    USAGE,
    FakeQuarantine,
    _both,
    _counts,
)

pytestmark = pytest.mark.integration

NODES = Path(__file__).resolve().parents[1] / "src" / "omnimarket" / "nodes"
_GRANTEE = re.compile(r"\bTO\s+((?:omninode|role_omni|tenant|onex)[a-z_]*)")


@asynccontextmanager
async def _throwaway_database() -> AsyncIterator[str]:
    password = os.environ.get(
        "INTEGRATION_POSTGRES_PASSWORD", os.environ.get("POSTGRES_PASSWORD", "")
    )
    if not password:
        pytest.skip("INTEGRATION_POSTGRES_PASSWORD not set")
    host = os.environ.get("INTEGRATION_POSTGRES_HOST", "localhost")
    port = os.environ.get("INTEGRATION_POSTGRES_PORT", "5432")
    user = os.environ.get("INTEGRATION_POSTGRES_USER", "postgres")
    server = f"postgresql://{quote_plus(user)}:{quote_plus(password)}@{host}:{port}"
    base = os.environ.get("INTEGRATION_POSTGRES_DB", "omnibase_infra")
    try:
        admin = await asyncpg.connect(f"{server}/{base}")
    except (OSError, asyncpg.PostgresError) as exc:
        pytest.skip(f"no reachable Postgres: {exc}")
    name = f"omn28425_{uuid4().hex[:12]}"
    try:
        await admin.execute(f"CREATE DATABASE {name}")
        yield f"{server}/{name}"
    finally:
        await admin.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")
        await admin.close()


async def _migrate(dsn: str, node: str, *, skip: str = "", only: str = "") -> None:
    conn = await asyncpg.connect(dsn)
    try:
        await conn.execute("CREATE SCHEMA IF NOT EXISTS omninode_internal")
        steps = sorted((NODES / node / "migrations").glob("*.sql"))
        # The roles the migrations grant to exist on a provisioned cluster.
        for role in sorted(
            {r for step in steps for r in _GRANTEE.findall(step.read_text("utf-8"))}
        ):
            if not await conn.fetchval(
                "SELECT 1 FROM pg_roles WHERE rolname = $1", role
            ):
                await conn.execute(f"CREATE ROLE {role} NOLOGIN")
        for step in steps:
            if (skip and step.name.startswith(skip)) or not step.name.startswith(only):
                continue
            sql = step.read_text(encoding="utf-8")
            # A throwaway database has no traffic, and one file is one transaction.
            await conn.execute(sql.replace(" INDEX CONCURRENTLY", " INDEX"))
    finally:
        await conn.close()


async def _replay(
    monkeypatch: pytest.MonkeyPatch, dsn: str
) -> ModelQuarantineReplayReport:
    def load(spec: Mapping[str, Any]) -> Any:
        if spec.get("boundary"):  # no record here reaches this writer
            return object()
        projection = ContractProjection(spec)
        writer = projection._writer
        monkeypatch.setattr(writer, "_db", AsyncpgAdapter(dsn))
        monkeypatch.setattr(writer, "publish_snapshot_delta", AsyncMock())
        return projection

    reader = FakeQuarantine(_both())
    handler = HandlerProjectionDlqRedrive(
        quarantine_reader=lambda: reader, projection_loader=load
    )
    result = await handler.handle(
        ModelProjectionDlqRedriveRequest(from_quarantine=True, write=True)
    )
    assert result.quarantine is not None
    return result.quarantine


@pytest.mark.integration
async def test_real_postgres_refused_then_replayed_with_counts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with _throwaway_database() as dsn:
        await _migrate(dsn, DOD, skip="0005")
        await _migrate(dsn, USAGE)

        refused = await _replay(monkeypatch, dsn)
        assert _counts(refused, DOD).failed == 1
        assert "UndefinedTableError" in _counts(refused, DOD).count_error
        assert _counts(refused, USAGE).present_before == {CALLS: 0}
        assert _counts(refused, USAGE).present_after == {CALLS: 1}

        await _migrate(dsn, DOD, only="0005")
        replayed = await _replay(monkeypatch, dsn)
        assert _counts(replayed, DOD).failed == 0
        assert _counts(replayed, DOD).present_before == {RUNS: 1, CRITERIA: 0}
        assert _counts(replayed, DOD).present_after == {RUNS: 1, CRITERIA: 2}
        assert _counts(replayed, USAGE).present_before == {CALLS: 1}
        assert _counts(replayed, USAGE).present_after == {CALLS: 1}
