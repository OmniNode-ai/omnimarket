# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The delegation quarantine replay against real Postgres.

The delegation and tenant registry migrations are applied to a throwaway
database, the writer connects as a role that row-level security binds, and the
replay runs twice. Reached with the INTEGRATION_POSTGRES_* settings, and skipped
without a server.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from typing import Any
from unittest.mock import AsyncMock
from urllib.parse import urlsplit, urlunsplit
from uuid import NAMESPACE_URL, uuid4, uuid5

import asyncpg
import pytest

from omnimarket.adapters.asyncpg_adapter import AsyncpgAdapter
from omnimarket.nodes.node_projection_delegation.handlers.handler_delegation import (
    DelegationProjectionRunner,
)
from omnimarket.nodes.node_projection_dlq_redrive_effect.handlers._delegation_boundary import (
    DelegationRedriveBoundary,
    _RedriveWriter,
)
from omnimarket.nodes.node_projection_dlq_redrive_effect.handlers._quarantine_delegation import (
    DelegationQuarantineProjection,
)
from omnimarket.nodes.node_projection_dlq_redrive_effect.handlers.handler_projection_dlq_redrive import (
    HandlerProjectionDlqRedrive,
)
from omnimarket.nodes.node_projection_dlq_redrive_effect.models import (
    EnumRedriveVerdict,
    ModelProjectionDlqRedriveRequest,
)
from tests.test_projection_redrive_quarantine_real_postgres_omn28425 import (
    _migrate,
    _throwaway_database,
)
from tests.test_redrive_quarantine_delegation_omn22811 import (
    _CAPPED,
    APPLIED,
    CID,
    EVENTS,
    FAILED_TOPIC,
    TENANT,
    Quarantine,
    _counts,
    _quarantined,
    _terminal,
)

pytestmark = pytest.mark.integration

_STATE = "delegation_budget_state"


async def _writer_dsn(dsn: str, role: str, secret: str) -> str:
    """A login that row-level security binds, over every relation migrated."""
    admin = await asyncpg.connect(dsn)
    try:
        await admin.execute(
            f"CREATE ROLE {role} LOGIN PASSWORD '{secret}' NOSUPERUSER NOBYPASSRLS"
        )
        for schema in ("public", "omninode_internal"):
            await admin.execute(f"GRANT USAGE ON SCHEMA {schema} TO {role}")
            await admin.execute(
                f"GRANT SELECT, INSERT, UPDATE, DELETE "
                f"ON ALL TABLES IN SCHEMA {schema} TO {role}"
            )
            await admin.execute(
                f"GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA {schema} TO {role}"
            )
    finally:
        await admin.close()
    parts = urlsplit(dsn)
    host = parts.netloc.rsplit("@", 1)[1]
    return urlunsplit(parts._replace(netloc=f"{role}:{secret}@{host}"))


async def _stored(dsn: str) -> dict[str, list[dict[str, Any]]]:
    admin = await asyncpg.connect(dsn)
    try:
        return {
            table: [
                dict(row)
                for row in await admin.fetch(
                    f"SELECT xmin::text AS row_version, * FROM {table}"
                )
            ]
            for table in (EVENTS, APPLIED, _STATE)
        }
    finally:
        await admin.close()


@asynccontextmanager
async def _delegation_database() -> AsyncIterator[tuple[str, str]]:
    """A migrated throwaway database with one registered tenant; yields the
    admin DSN and the DSN of a login that row-level security binds."""
    async with _throwaway_database() as dsn:
        await _migrate(dsn, "node_projection_tenant_registry")
        await _migrate(dsn, "node_projection_delegation")
        admin = await asyncpg.connect(dsn)
        try:
            await admin.execute(
                "INSERT INTO tenant_registry_mirror "
                "(tenant_slug, tenant_uuid, status) VALUES ($1, $2, 'active')",
                "replay-proof",
                TENANT,
            )
        finally:
            await admin.close()
        role = f"omn22811_w_{uuid4().hex[:12]}"
        writer = await _writer_dsn(dsn, role, uuid4().hex)
        try:
            yield dsn, writer
        finally:
            # The role holds grants in the throwaway database, so they go first.
            admin = await asyncpg.connect(dsn)
            try:
                await admin.execute(f"DROP OWNED BY {role}")
                await admin.execute(f"DROP ROLE {role}")
            finally:
                await admin.close()


def _capped_tier(monkeypatch: pytest.MonkeyPatch) -> None:
    for module in (
        "node_projection_delegation.handlers.handler_delegation",
        "node_projection_dlq_redrive_effect.handlers._quarantine_delegation",
    ):
        monkeypatch.setattr(
            f"omnimarket.nodes.{module}.resolve_tier_cost", lambda _tier: _CAPPED
        )


async def test_real_postgres_delegation_replay_twice_changes_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _capped_tier(monkeypatch)
    async with _delegation_database() as (dsn, writer_dsn):
        database = AsyncpgAdapter(writer_dsn)
        await database.connect()
        runner = DelegationProjectionRunner(publish_fn=AsyncMock())
        monkeypatch.setattr(runner, "_db", database)

        def load(spec: Mapping[str, Any]) -> Any:
            if spec["node"] != "node_projection_delegation":
                return object()
            return DelegationQuarantineProjection(
                spec, boundary=lambda: DelegationRedriveBoundary(runner)
            )

        handler = HandlerProjectionDlqRedrive(
            quarantine_reader=lambda: Quarantine(
                [_quarantined(FAILED_TOPIC, _terminal())]
            ),
            projection_loader=load,
        )

        async def replay(*, write: bool) -> Any:
            result = await handler.handle(
                ModelProjectionDlqRedriveRequest(from_quarantine=True, write=write)
            )
            assert result.quarantine is not None
            return result.verdict, result.quarantine

        try:
            verdict, dry = await replay(write=False)
            assert verdict is EnumRedriveVerdict.DRY_RUN
            assert _counts(dry, FAILED_TOPIC).present_before == {EVENTS: 0, APPLIED: 0}
            assert (await _stored(dsn))[EVENTS] == []

            verdict, first = await replay(write=True)
            assert verdict is EnumRedriveVerdict.REDRIVEN, first.named
            assert _counts(first, FAILED_TOPIC).present_after == {
                EVENTS: 1,
                APPLIED: 1,
            }
            written = await _stored(dsn)
            assert [r["correlation_id"] for r in written[EVENTS]] == [CID]
            assert len(written[APPLIED]) == 1
            assert len(written[_STATE]) == 1

            verdict, second = await replay(write=True)
            assert verdict is EnumRedriveVerdict.REDRIVEN, second.named
            assert _counts(second, FAILED_TOPIC).present_before == {
                EVENTS: 1,
                APPLIED: 1,
            }
            assert await _stored(dsn) == written
        finally:
            await database.close()


@pytest.mark.integration
async def test_real_postgres_replay_on_its_own_boundary_stops_its_producers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The handler's own boundary opens and closes real pools for each record;
    only the broker client is a double. Nothing it opened is left open."""
    _capped_tier(monkeypatch)
    producers: list[Any] = []

    def build(**_: Any) -> Any:
        producer = AsyncMock()
        producers.append(producer)
        return producer

    runs = [str(uuid5(NAMESPACE_URL, f"run-{n}")) for n in range(5)]
    opened: list[AsyncpgAdapter] = []
    async with _delegation_database() as (dsn, writer_dsn):

        async def _open(writer: _RedriveWriter) -> None:
            database = AsyncpgAdapter(writer_dsn)
            await database.connect()
            opened.append(database)
            vars(writer)["_db"] = database

        monkeypatch.setattr(_RedriveWriter, "open_databases", _open)
        monkeypatch.setattr(
            _RedriveWriter,
            "kafka_bootstrap_servers",
            property(lambda _writer: "broker.invalid:9092"),
        )
        monkeypatch.setattr("omnimarket.projection.runner.AIOKafkaProducer", build)
        result = await HandlerProjectionDlqRedrive(
            quarantine_reader=lambda: Quarantine(
                [_quarantined(FAILED_TOPIC, _terminal(cid)) for cid in runs]
            )
        ).handle(ModelProjectionDlqRedriveRequest(from_quarantine=True, write=True))

        assert result.verdict is EnumRedriveVerdict.REDRIVEN, result.quarantine
        stored = await _stored(dsn)
        assert sorted(r["correlation_id"] for r in stored[EVENTS]) == sorted(runs)
    assert opened
    assert not any(database.is_connected for database in opened)
    started = sum(p.start.await_count for p in producers)
    assert started > 0
    assert sum(p.stop.await_count for p in producers) == started
