# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28615: a delegation row and its key are the pair of tenant and run number.

Two tenants send a terminal with the same correlation_id. Each must keep its own
row, on real Postgres with this node's full migration set, through the real
``project_event()``, for a login the row rule binds and for one it does not.

The database is the ``INTEGRATION_POSTGRES_*`` one when its password is set, and
otherwise a disposable native cluster. A host with neither FAILS rather than
skips: a skipped proof exits 0 although it proved nothing.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any
from uuid import uuid4

import asyncpg
import pytest

from omnimarket.nodes.node_projection_delegation.handlers.handler_delegation import (
    DelegationProjectionRunner,
)
from omnimarket.nodes.node_projection_delegation.handlers.handler_projection_delegation import (
    stored_tenant_run,
)
from omnimarket.projection.runner import MessageMeta
from omnimarket.projection.snapshot_publisher import encode_snapshot_delta
from omnimarket.projection.sqlite_database import SqliteDatabaseAdapter
from tests.test_omn20162_backend_id_and_host_real_postgres import (
    _runner,
    dsn,
    local_postgres,
)
from tests.unit.projection.test_delegation_backend_id_and_host_omn20162 import (
    _skill_terminal,
)

__all__ = ["dsn", "local_postgres"]

_TENANT_A = "91c74442-1233-4c97-b191-911a10346fdf"
_TENANT_B = "79afa726-3852-464f-b7a4-d4b8b9c75ee7"
# The two tenants' wire identities; the writer maps each slug to its UUID.
_SLUG_A = "beta-business-proof"
_SLUG_B = "beta-gateway-canary-79afa7263852"
_SELECT = (
    "SELECT tenant_id::text AS tenant_id, response_text FROM delegation_events "
    "WHERE correlation_id = $1 ORDER BY response_text"
)


def _terminal(tenant: str, correlation_id: str, response: str) -> dict[str, Any]:
    payload = _skill_terminal([])
    payload.update(tenant_id=tenant, correlation_id=correlation_id, response=response)
    return payload


def _meta(offset: int, correlation_id: str) -> MessageMeta:
    return MessageMeta(partition=0, offset=offset, fallback_id=correlation_id)


@asynccontextmanager
async def _bound_login(
    runner: DelegationProjectionRunner,
    admin: asyncpg.Connection,
    schema: str,
    dsn_url: str | None,
) -> AsyncIterator[None]:
    """Make the runner write as a role that row-level security binds."""
    role = f"omn28615_writer_{uuid4().hex[:12]}"
    await admin.execute(f"CREATE ROLE {role} NOLOGIN NOSUPERUSER NOBYPASSRLS")
    await admin.execute(f"GRANT USAGE ON SCHEMA {schema} TO {role}")
    await admin.execute(f"GRANT ALL ON ALL TABLES IN SCHEMA {schema} TO {role}")
    await admin.execute(f"GRANT ALL ON ALL SEQUENCES IN SCHEMA {schema} TO {role}")
    adapter: Any = runner.db
    superuser_pool = adapter._pool
    bound = await asyncpg.create_pool(
        dsn_url or superuser_pool._connect_args[0],
        min_size=1,
        max_size=3,
        server_settings={"search_path": f"{schema},public", "role": role},
    )
    adapter._pool = bound
    try:
        yield
    finally:
        adapter._pool = superuser_pool
        await bound.close()
        await admin.execute(f"DROP OWNED BY {role}")
        await admin.execute(f"DROP ROLE {role}")


@pytest.mark.integration
@pytest.mark.parametrize("bound", [True, False], ids=["bound", "unbound"])
async def test_two_tenants_with_one_run_number_keep_two_rows(
    dsn: str | None, bound: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    cid = str(uuid4())
    published: list[tuple[Any, dict[str, Any]]] = []

    async with _runner(dsn) as (runner, admin, schema):
        real_publish = runner.publish_snapshot_delta

        async def record(exposure: Any, **kwargs: Any) -> bool:
            if exposure.table == "delegation_events":
                published.append((exposure, kwargs["row"]))
            return await real_publish(exposure, **kwargs)

        monkeypatch.setattr(runner, "publish_snapshot_delta", record)
        login = _bound_login(runner, admin, schema, dsn) if bound else _no_change()
        async with login:
            topic = runner._topic_delegate_skill_completed
            for offset, (tenant, text) in enumerate(
                [(_SLUG_A, "a-first"), (_SLUG_B, "b-first"), (_SLUG_A, "a-again")]
            ):
                assert await runner.project_event(
                    topic, _terminal(tenant, cid, text), _meta(offset, cid)
                )
            stored = await stored_tenant_run(
                runner.db, "delegation_events", cid, _TENANT_B
            )
            assert [r["response_text"] for r in stored] == ["b-first"]
        rows = [dict(r) for r in await admin.fetch(_SELECT, cid)]

    assert rows == [
        {"tenant_id": _TENANT_A, "response_text": "a-again"},
        {"tenant_id": _TENANT_B, "response_text": "b-first"},
    ]
    keys: dict[str, set[bytes]] = {}
    for exposure, row in published:
        message = encode_snapshot_delta(
            exposure,
            op="upsert",
            row=row,
            source_event_id=cid,
            source_topic="t",
            source_partition=0,
            source_offset=0,
            observed_at="2026-01-01T00:00:00+00:00",
        )
        assert message is not None
        keys.setdefault(exposure.topic, set()).add(message.key)
    assert keys, "no per-row snapshot was published"
    assert all(len(found) == 2 for found in keys.values()), keys


@asynccontextmanager
async def _no_change() -> AsyncIterator[None]:
    yield


def test_the_local_store_takes_the_pair_as_its_conflict_target(tmp_path: Any) -> None:
    store = SqliteDatabaseAdapter(tmp_path / "evidence.db")
    key = "tenant_id,correlation_id"
    row: dict[str, object] = {
        "tenant_id": _TENANT_A,
        "correlation_id": str(uuid4()),
        "task_type": "test",
        "delegated_to": "local",
        "response_text": "first",
    }
    assert store.upsert("delegation_events", key, row)
    assert store.upsert("delegation_events", key, {**row, "response_text": "again"})
    stored = store.query("delegation_events", {"correlation_id": row["correlation_id"]})
    assert [r["response_text"] for r in stored] == ["again"]
