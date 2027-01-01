# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-16316: real-Postgres write-path gate for the tenant-credentials projection.

Required companion under this repo's projection-write-path real-DB gate
(``scripts/ci/check_projection_write_path_db_gate.py``, OMN-15909) because
this PR touches ``handler_tenant_credentials_projection.py``. The mock-DB
unit tests in ``tests/test_omn16316_tenant_credentials_projection.py`` prove
the SQL text and bound-argument shape; only a real Postgres connection
enforces actual column types via asyncpg's extended query protocol (the
OMN-15905 failure class this gate exists to catch).

Harness mirrors ``tests/test_omn16150_publish_snapshot_delta_delete_real_postgres.py``
byte-for-byte in spirit: disposable per-run schema, real ``AsyncpgAdapter``,
SKIPS (never ERRORs) without a reachable database.

OMN-14355 note: ``handler_tenant_credentials_projection.py`` also touches
this file's write-path glob when ``handle()``'s single positional param is
renamed to the canonical ``request`` (the shape the shared
``runtime_local_adapter`` dispatches through). That rename is dispatch-shim
only -- ``handle()`` still delegates unchanged to ``project_event()``, which
is what this file's tests drive against real Postgres. A dedicated real-DB
test of ``handle()`` itself was deliberately NOT added: ``handle()`` wraps
its delegation in a synchronous ``asyncio.run()`` call, which cannot be
invoked from inside a pytest-asyncio test coroutine (nested-loop
``RuntimeError``), and reusing this file's pooled ``AsyncpgAdapter`` across
two sequential ``asyncio.run()`` calls is unsafe (asyncpg pools are bound to
the event loop that created them). ``handle()``'s pure dispatch/param-shape
behavior (no DB) is covered by a mock-DB unit test in
``tests/test_omn16316_tenant_credentials_projection.py`` instead.

CodeRabbit round (omnimarket#2117) note: the same write-path glob is also
touched by threading ``tenant_id=str(row["tenant_id"])`` into
``publish_snapshot_delta()`` (previously defaulted to ``"omninode"``, a
cross-tenant snapshot-header bug). That change is downstream of the SQL
``RETURNING`` row this file's tests already prove correctly typed
(``test_registered_inserts_a_correctly_typed_row`` asserts
``row["tenant_id"] == "omninode"``) -- it does not change any SQL text or
bound-argument shape itself, only which already-real value gets forwarded to
a Kafka-facing call this file's harness has no producer to exercise. Covered
instead by a mock-DB regression test,
``test_credential_registered_snapshot_publish_uses_the_rows_own_tenant_id``,
in ``tests/test_omn16316_tenant_credentials_projection.py``.
"""

from __future__ import annotations

import contextlib
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus
from uuid import uuid4

import asyncpg
import pytest

from omnimarket.adapters.asyncpg_adapter import AsyncpgAdapter
from omnimarket.nodes.node_projection_tenant_credentials.handlers.handler_tenant_credentials_projection import (
    HandlerTenantCredentialsProjectionRunner,
)
from omnimarket.projection.runner import MessageMeta
from omnimarket.routing.tenant_overlay_resolver import BYOK_ALL_TASK_TYPES
from tests.conftest import _CROSS_NODE_MIGRATION_ROLES
from tests.helpers.isolated_schema_sql import for_isolated_schema
from tests.nodes.scratch_identity_postgres import server_or_scratch_dsn

_MIGRATIONS_DIR = (
    Path(__file__).resolve().parents[1]
    / "src"
    / "omnimarket"
    / "nodes"
    / "node_projection_tenant_credentials"
    / "migrations"
)
# All migrations, in filename order -- matches the deployed convention of
# running every 000N_*.sql file in sequence (see node_projection_registration
# for the precedent of later files ALTERing a table 0000 created). OMN-16324
# added 0001_relax_name_provider_not_null.sql; a single hardcoded 0000 path
# here would silently skip it and mask the NOT NULL violation it fixes.
_MIGRATIONS = sorted(_MIGRATIONS_DIR.glob("*.sql"))

# OMN-17372: this projection's SECOND write target. The relation is created and
# owned by node_delegation_routing_reducer's own migration -- this handler adds
# a writer, not a table -- so the provisioner applies that file too. Without it
# the overlay write would raise UndefinedTable and every test below would fail
# for the wrong reason.
_OVERLAY_MIGRATIONS_DIR = (
    Path(__file__).resolve().parents[1]
    / "src"
    / "omnimarket"
    / "nodes"
    / "node_delegation_routing_reducer"
    / "migrations"
)
_OVERLAY_MIGRATIONS = sorted(_OVERLAY_MIGRATIONS_DIR.glob("*.sql"))

TOPIC_REGISTERED = "onex.evt.omnimarket.credential-registered.v1"
TOPIC_REVOKED = "onex.evt.omnimarket.credential-revoked.v1"

# A non-house tenant: HOUSE_TENANT_SLUG short-circuits overlay RESOLUTION, so
# proving the overlay half against "omninode" would prove a row nothing reads.
#
# OMN-26594: the projection resolves a slug to the tenant UUID through
# ``tenant_registry_mirror`` before it writes, and this disposable schema holds
# no mirror, so these tests carry the UUID form the router reads by; a UUID is
# written as given.
BYOK_TENANT = "5d1f6c1e-0b4a-4c53-8f0e-3b8f1b9a7c01"
HOUSE_TENANT = "9c2e7d3f-1a5b-4d64-9a1f-4c9a2c0b8d12"
LOCAL_INSTALL_TENANT = "b3a8e4d0-2c6d-4e75-8b20-5dab3d1c9e23"


_resolved_dsn: str | None = None


def _base_dsn() -> str:
    return _resolved_dsn or _server_dsn()


def _server_dsn() -> str:
    password = os.environ.get(
        "INTEGRATION_POSTGRES_PASSWORD", os.environ.get("POSTGRES_PASSWORD", "")
    )
    host = os.environ.get("INTEGRATION_POSTGRES_HOST", "localhost")
    port = os.environ.get("INTEGRATION_POSTGRES_PORT", "5432")
    user = os.environ.get("INTEGRATION_POSTGRES_USER", "postgres")
    db = os.environ.get("INTEGRATION_POSTGRES_DB", "omnibase_infra")
    return f"postgresql://{quote_plus(user)}:{quote_plus(password)}@{host}:{port}/{db}"


async def _connect() -> asyncpg.Connection:
    """The provisioned server, else a throwaway one; with neither the run is not run, never passed."""
    global _resolved_dsn
    provisioned = os.environ.get(
        "INTEGRATION_POSTGRES_PASSWORD", os.environ.get("POSTGRES_PASSWORD", "")
    )
    _resolved_dsn = await server_or_scratch_dsn(_server_dsn() if provisioned else None)
    return await asyncpg.connect(_resolved_dsn)


@asynccontextmanager
async def _provisioned_runner() -> AsyncIterator[
    tuple[HandlerTenantCredentialsProjectionRunner, asyncpg.Connection, str]
]:
    admin_conn = await _connect()
    schema = f"omn16316_{uuid4().hex[:16]}"
    pool: asyncpg.Pool | None = None
    try:
        await admin_conn.execute(_CROSS_NODE_MIGRATION_ROLES)
        await admin_conn.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
        await admin_conn.execute(f"CREATE SCHEMA {schema}")
        await admin_conn.execute(f"SET search_path TO {schema}, public")
        for migration in (*_MIGRATIONS, *_OVERLAY_MIGRATIONS):
            await admin_conn.execute(
                for_isolated_schema(migration.read_text(encoding="utf-8"))
            )

        pool = await asyncpg.create_pool(
            _base_dsn(),
            min_size=1,
            max_size=3,
            server_settings={"search_path": f"{schema},public"},
        )
        adapter = AsyncpgAdapter(dsn=_base_dsn())
        adapter._pool = pool

        runner = HandlerTenantCredentialsProjectionRunner()
        runner._db = adapter

        yield runner, admin_conn, schema
    finally:
        if pool is not None:
            with contextlib.suppress(Exception):
                await pool.close()
        with contextlib.suppress(Exception):
            await admin_conn.execute("SET search_path TO public")
            await admin_conn.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
        await admin_conn.close()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_ordered_models_compare_and_swap_real_postgres() -> None:
    """T5: actual SQL types and same-version competing list replacements."""
    import json

    async with _provisioned_runner() as (runner, conn, _schema):
        ref = f"cred_{BYOK_TENANT}_test_models"
        for offset, (models, version) in enumerate(
            [
                (["vendor/a", "vendor/b"], None),
                (["vendor/b", "vendor/a"], 1),
                (["vendor/c"], 1),
            ]
        ):
            payload = {
                "tenant_id": BYOK_TENANT,
                "provider": "openrouter",
                "name": "ordered-test",
                "api_key_ref": ref,
                "models": models,
                "metadata": {"model": models[0]},
                "expected_version": version,
            }
            assert await runner.project_event(
                TOPIC_REGISTERED,
                payload,
                MessageMeta(
                    partition=0,
                    offset=offset,
                    fallback_id=f"models-{offset}",
                    topic=TOPIC_REGISTERED,
                ),
            )
        row = dict(
            await conn.fetchrow(
                "SELECT * FROM delegation_routing_tenant_overlay WHERE tenant_id=$1",
                BYOK_TENANT,
            )
        )
        actual = row.get("models")
        assert (json.loads(actual) if isinstance(actual, str) else actual) == [
            "vendor/b",
            "vendor/a",
        ]
        assert row.get("version") == 2
        assert row["model_name"] == "vendor/b"
        assert row["secret_ref"] == ref


@pytest.mark.integration
@pytest.mark.asyncio
async def test_sync_ordered_models_concurrent_replace_real_postgres() -> None:
    """Catch sync JSONB binding errors and two writers accepting one version.

    The asynchronous runner's test cannot exercise psycopg2's list adaptation
    or the synchronous adapter's tenant-scoped transaction boundary. This uses
    the existing disposable hosted-CI schema, never a deployed lane database.
    """
    import asyncio
    import json
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from omnimarket.nodes.node_projection_tenant_credentials.handlers.handler_tenant_credentials_store import (
        apply_credential_registered,
    )
    from omnimarket.projection.postgres_sync_database import (
        PostgresSyncProjectionAdapter,
    )

    async with _provisioned_runner() as (_runner, conn, schema):
        ref = f"cred_{BYOK_TENANT}_sync_models"

        def register(models: list[str], version: int | None = None) -> None:
            apply_credential_registered(
                {
                    "tenant_id": BYOK_TENANT,
                    "provider": "openrouter",
                    "name": "sync-ordered-test",
                    "api_key_ref": ref,
                    "models": models,
                    "metadata": {"model": models[0]},
                    "expected_version": version,
                },
                PostgresSyncProjectionAdapter(_base_dsn(), schema=schema),
            )

        await asyncio.to_thread(register, ["vendor/a", "vendor/b"])
        choices = [["vendor/b", "vendor/a"], ["vendor/c", "vendor/d"]]
        ready = Barrier(2, timeout=10)

        def replace(models: list[str]) -> None:
            ready.wait()
            register(models, 1)

        def compete() -> None:
            with ThreadPoolExecutor(max_workers=2) as pool:
                list(pool.map(replace, choices))

        await asyncio.to_thread(compete)
        row = await conn.fetchrow(
            "SELECT models, version, model_name, secret_ref "
            "FROM delegation_routing_tenant_overlay WHERE tenant_id=$1",
            BYOK_TENANT,
        )
        assert row is not None
        models = (
            json.loads(row["models"])
            if isinstance(row["models"], str)
            else row["models"]
        )
        assert models in choices
        assert row["version"] == 2
        assert row["model_name"] == models[0]
        assert row["secret_ref"] == ref


@pytest.mark.integration
@pytest.mark.asyncio
async def test_sync_concurrent_revokes_raise_version_twice_real_postgres() -> None:
    """OMN-21217: the sync adapter raises the key's version in SQL, so two
    concurrent revokes over one stored key raise it twice, as the async
    runner's ON CONFLICT does; a read-then-write would end one short.
    """
    import asyncio
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from omnimarket.nodes.node_projection_tenant_credentials.handlers.handler_tenant_credentials_store import (
        apply_credential_registered,
        apply_credential_revoked,
    )
    from omnimarket.projection.postgres_sync_database import (
        PostgresSyncProjectionAdapter,
    )

    async with _provisioned_runner() as (_runner, conn, schema):
        ref = f"cred_{BYOK_TENANT}_sync_version"
        data = {
            "tenant_id": BYOK_TENANT,
            "provider": "openrouter",
            "name": "sync-version-test",
            "api_key_ref": ref,
            "models": ["vendor/a"],
            "metadata": {"model": "vendor/a"},
        }

        def adapter() -> PostgresSyncProjectionAdapter:
            return PostgresSyncProjectionAdapter(_base_dsn(), schema=schema)

        async def version() -> int:
            value = await conn.fetchval(
                "SELECT version FROM tenant_inference_credentials WHERE api_key_ref=$1",
                ref,
            )
            assert isinstance(value, int)
            return value

        await asyncio.to_thread(apply_credential_registered, dict(data), adapter())
        before = await version()
        ready = Barrier(2, timeout=10)

        def revoke(_: int) -> None:
            ready.wait()
            apply_credential_revoked(dict(data), adapter())

        def compete() -> None:
            with ThreadPoolExecutor(max_workers=2) as pool:
                list(pool.map(revoke, range(2)))

        await asyncio.to_thread(compete)
        assert await version() == before + 2


@pytest.mark.integration
class TestRealPostgresWritePath:
    async def test_registered_inserts_a_correctly_typed_row(self) -> None:
        async with _provisioned_runner() as (runner, admin_conn, _schema):
            ref = f"cred_omninode_openrouter_{uuid4().hex[:12]}"
            ok = await runner.project_event(
                TOPIC_REGISTERED,
                {
                    "tenant_id": HOUSE_TENANT,
                    "provider": "openrouter",
                    "name": "real-pg-proof",
                    "api_key_ref": ref,
                },
                MessageMeta(
                    partition=0, offset=0, fallback_id=ref, topic=TOPIC_REGISTERED
                ),
            )
            assert ok is True

            row = await admin_conn.fetchrow(
                "SELECT api_key_ref, tenant_id, name, provider, created_at, "
                "revoked_at FROM tenant_inference_credentials WHERE api_key_ref = $1",
                ref,
            )
            assert row is not None
            assert row["api_key_ref"] == ref
            assert row["tenant_id"] == HOUSE_TENANT
            assert row["name"] == "real-pg-proof"
            assert row["provider"] == "openrouter"
            assert row["created_at"] is not None
            assert row["revoked_at"] is None

    async def test_revoked_sets_revoked_at_without_deleting_the_row(self) -> None:
        async with _provisioned_runner() as (runner, admin_conn, _schema):
            ref = f"cred_omninode_openai_{uuid4().hex[:12]}"
            await runner.project_event(
                TOPIC_REGISTERED,
                {
                    "tenant_id": HOUSE_TENANT,
                    "provider": "openai",
                    "name": "real-pg-revoke-proof",
                    "api_key_ref": ref,
                },
                MessageMeta(
                    partition=0, offset=0, fallback_id=ref, topic=TOPIC_REGISTERED
                ),
            )

            ok = await runner.project_event(
                TOPIC_REVOKED,
                {"tenant_id": HOUSE_TENANT, "api_key_ref": ref},
                MessageMeta(
                    partition=0, offset=1, fallback_id=ref, topic=TOPIC_REVOKED
                ),
            )
            assert ok is True

            row = await admin_conn.fetchrow(
                "SELECT api_key_ref, revoked_at FROM tenant_inference_credentials "
                "WHERE api_key_ref = $1",
                ref,
            )
            assert row is not None, "revoke must never delete the row"
            assert row["revoked_at"] is not None

    async def test_revoke_of_unknown_ref_persists_a_tombstone_not_an_error(
        self,
    ) -> None:
        """OMN-16324: a revoke for a ref never seen by register is no longer
        a bare no-op -- it must persist a tombstone row (name/provider NULL,
        revoked_at set) rather than silently doing nothing."""
        async with _provisioned_runner() as (runner, admin_conn, _schema):
            ref = "cred_never_registered"
            ok = await runner.project_event(
                TOPIC_REVOKED,
                {"tenant_id": HOUSE_TENANT, "api_key_ref": ref},
                MessageMeta(
                    partition=0,
                    offset=0,
                    fallback_id="never",
                    topic=TOPIC_REVOKED,
                ),
            )
            assert ok is True

            row = await admin_conn.fetchrow(
                "SELECT api_key_ref, tenant_id, name, provider, revoked_at "
                "FROM tenant_inference_credentials WHERE api_key_ref = $1",
                ref,
            )
            assert row is not None, "revoke-before-register must persist a tombstone"
            assert row["tenant_id"] == HOUSE_TENANT
            assert row["name"] is None
            assert row["provider"] is None
            assert row["revoked_at"] is not None

    async def test_revoke_before_register_out_of_order_keeps_credential_revoked(
        self,
    ) -> None:
        """OMN-16324 regression: this is the exact reproduction from the
        ticket -- a credential-revoked event lands BEFORE its matching
        credential-registered event (the two are published to separate Kafka
        topics with no cross-topic ordering guarantee). Against the
        pre-fix handler this fails: the revoke matches zero rows (no-op),
        then the register's ``INSERT ... ON CONFLICT DO UPDATE`` creates the
        row fresh with revoked_at = NULL, silently un-revoking the
        credential. The fixed handler must leave the credential revoked."""
        async with _provisioned_runner() as (runner, admin_conn, _schema):
            ref = f"cred_omninode_openrouter_{uuid4().hex[:12]}"

            revoke_ok = await runner.project_event(
                TOPIC_REVOKED,
                {"tenant_id": HOUSE_TENANT, "api_key_ref": ref},
                MessageMeta(
                    partition=1, offset=0, fallback_id=ref, topic=TOPIC_REVOKED
                ),
            )
            assert revoke_ok is True

            register_ok = await runner.project_event(
                TOPIC_REGISTERED,
                {
                    "tenant_id": HOUSE_TENANT,
                    "provider": "openrouter",
                    "name": "raced-registration",
                    "api_key_ref": ref,
                },
                MessageMeta(
                    partition=0, offset=0, fallback_id=ref, topic=TOPIC_REGISTERED
                ),
            )
            assert register_ok is True

            row = await admin_conn.fetchrow(
                "SELECT api_key_ref, tenant_id, name, provider, revoked_at "
                "FROM tenant_inference_credentials WHERE api_key_ref = $1",
                ref,
            )
            assert row is not None
            assert row["tenant_id"] == HOUSE_TENANT
            # The register event fills in name/provider onto the tombstone...
            assert row["name"] == "raced-registration"
            assert row["provider"] == "openrouter"
            # ...but must NOT resurrect the credential.
            assert row["revoked_at"] is not None, (
                "revoke-before-register must not be silently un-revoked by "
                "the later out-of-order register"
            )

    async def test_revoke_is_idempotent_and_keeps_earliest_timestamp(self) -> None:
        """A repeat revoke (normal order: register, revoke, revoke again)
        must not bump revoked_at -- the UPSERT's COALESCE keeps the earliest
        revocation timestamp, matching the pre-fix no-op-on-second-revoke
        behavior."""
        async with _provisioned_runner() as (runner, admin_conn, _schema):
            ref = f"cred_omninode_openai_{uuid4().hex[:12]}"
            await runner.project_event(
                TOPIC_REGISTERED,
                {
                    "tenant_id": HOUSE_TENANT,
                    "provider": "openai",
                    "name": "double-revoke-proof",
                    "api_key_ref": ref,
                },
                MessageMeta(
                    partition=0, offset=0, fallback_id=ref, topic=TOPIC_REGISTERED
                ),
            )
            await runner.project_event(
                TOPIC_REVOKED,
                {"tenant_id": HOUSE_TENANT, "api_key_ref": ref},
                MessageMeta(
                    partition=0, offset=1, fallback_id=ref, topic=TOPIC_REVOKED
                ),
            )
            first_revoked_at = await admin_conn.fetchval(
                "SELECT revoked_at FROM tenant_inference_credentials "
                "WHERE api_key_ref = $1",
                ref,
            )
            assert first_revoked_at is not None

            await runner.project_event(
                TOPIC_REVOKED,
                {"tenant_id": HOUSE_TENANT, "api_key_ref": ref},
                MessageMeta(
                    partition=0, offset=2, fallback_id=ref, topic=TOPIC_REVOKED
                ),
            )
            second_revoked_at = await admin_conn.fetchval(
                "SELECT revoked_at FROM tenant_inference_credentials "
                "WHERE api_key_ref = $1",
                ref,
            )
            assert second_revoked_at == first_revoked_at


@pytest.mark.integration
class TestRealPostgresRoutingOverlayWritePath:
    """OMN-17372 blocker b3, against real Postgres.

    The unit tests prove SQL text and bound-argument shape. Only a real
    connection proves the ``INSERT ... SELECT ... WHERE NOT EXISTS ... ON
    CONFLICT`` form parses, that the explicit ``::TEXT`` / ``::INTEGER`` casts
    satisfy asyncpg's extended query protocol with NULL-able integers, and that
    the unique constraint actually converges a redelivery instead of raising --
    the OMN-15905 failure class this whole file exists to catch.
    """

    @staticmethod
    def _register(ref: str, *, provider: str = "openrouter") -> dict[str, Any]:
        return {
            "tenant_id": BYOK_TENANT,
            "provider": provider,
            "name": "byok-route-proof",
            "api_key_ref": ref,
        }

    async def test_registration_mints_a_routing_overlay_row(self) -> None:
        async with _provisioned_runner() as (runner, admin_conn, _schema):
            ref = f"cred_{BYOK_TENANT}_openrouter_{uuid4().hex[:12]}"
            assert await runner.project_event(
                TOPIC_REGISTERED,
                self._register(ref),
                MessageMeta(
                    partition=0, offset=0, fallback_id=ref, topic=TOPIC_REGISTERED
                ),
            )

            row = await admin_conn.fetchrow(
                "SELECT tenant_id, task_type, backend_id, provider, endpoint_url, model_name, "
                "secret_ref, timeout_ms, max_tokens "
                "FROM delegation_routing_tenant_overlay WHERE tenant_id = $1",
                BYOK_TENANT,
            )
            assert row is not None, (
                "registering a BYOK key must mint the route that selects it; "
                "before OMN-17372 this table had no writer of any kind"
            )
            assert row["task_type"] == BYOK_ALL_TASK_TYPES
            assert row["secret_ref"] == ref
            assert row["provider"] == "openrouter"
            assert row["endpoint_url"].startswith("https://openrouter.ai/")
            # Never a house ref.
            assert not row["secret_ref"].startswith("llm.")

    async def test_the_registered_plan_selects_which_glm_endpoint_the_row_addresses(
        self,
    ) -> None:
        """OMN-20157: one provider, one customer route, never the Coding Plan.

        The plan rides the event's ``metadata``; the overlay row records it
        through the ``backend_id`` it is minted with. A general-API credential,
        and an event from before plans existed (no plan), mint the general-API
        route. A credential naming the Coding Plan mints NO route: z.ai's terms
        bar that quota from third-party systems, so the writer leaves the
        credential catalogued and unrouted. Against a real connection because
        the plan-selected values flow through the same typed
        ``INSERT ... SELECT`` the OMN-15905 class of defect lives in.
        """
        expected: dict[str | None, tuple[str, str] | None] = {
            "general_api": ("byok-glm-general", "/api/paas/v4/"),
            None: ("byok-glm-general", "/api/paas/v4/"),
            "coding_plan": None,
        }
        for plan, minted in expected.items():
            async with _provisioned_runner() as (runner, admin_conn, _schema):
                ref = f"cred_{BYOK_TENANT}_glm_{uuid4().hex[:12]}"
                event = self._register(ref, provider="glm")
                event["metadata"] = {"model": "glm-5.3-flash"}
                if plan is not None:
                    event["metadata"]["plan"] = plan
                assert await runner.project_event(
                    TOPIC_REGISTERED,
                    event,
                    MessageMeta(
                        partition=0, offset=0, fallback_id=ref, topic=TOPIC_REGISTERED
                    ),
                )

                row = await admin_conn.fetchrow(
                    "SELECT backend_id, provider, endpoint_url, model_name, "
                    "secret_ref, timeout_ms, max_tokens "
                    "FROM delegation_routing_tenant_overlay WHERE tenant_id = $1",
                    BYOK_TENANT,
                )
                if minted is None:
                    assert row is None, (
                        "a Coding Plan credential must mint no customer route "
                        "(OMN-20157, z.ai subscription terms section 4)"
                    )
                    continue
                backend_id, path = minted
                assert row is not None
                assert row["backend_id"] == backend_id
                assert row["provider"] == "glm"
                assert path in row["endpoint_url"]
                assert "/api/coding/" not in row["endpoint_url"]
                assert row["model_name"] == event["metadata"]["model"]
                assert row["secret_ref"] == ref
                # OMN-27504: the row declares no budget; the model catalogue and
                # delegation_limits.v1.yaml supply both at routing, so the
                # nullable integer columns stay null through the same
                # INSERT ... SELECT.
                assert row["timeout_ms"] is None
                assert row["max_tokens"] is None

    async def test_redelivery_converges_to_one_row(self) -> None:
        async with _provisioned_runner() as (runner, admin_conn, _schema):
            ref = f"cred_{BYOK_TENANT}_openrouter_{uuid4().hex[:12]}"
            for offset in (0, 1, 2):
                assert await runner.project_event(
                    TOPIC_REGISTERED,
                    self._register(ref),
                    MessageMeta(
                        partition=0,
                        offset=offset,
                        fallback_id=ref,
                        topic=TOPIC_REGISTERED,
                    ),
                )

            count = await admin_conn.fetchval(
                "SELECT count(*) FROM delegation_routing_tenant_overlay "
                "WHERE tenant_id = $1",
                BYOK_TENANT,
            )
            assert count == 1

    async def test_a_second_key_repoints_the_same_row(self) -> None:
        """One route per tenant: re-registering swaps the ref, never forks."""
        async with _provisioned_runner() as (runner, admin_conn, _schema):
            first = f"cred_{BYOK_TENANT}_openrouter_{uuid4().hex[:12]}"
            second = f"cred_{BYOK_TENANT}_openrouter_{uuid4().hex[:12]}"
            for offset, ref in ((0, first), (1, second)):
                await runner.project_event(
                    TOPIC_REGISTERED,
                    self._register(ref),
                    MessageMeta(
                        partition=0,
                        offset=offset,
                        fallback_id=ref,
                        topic=TOPIC_REGISTERED,
                    ),
                )

            rows = await admin_conn.fetch(
                "SELECT secret_ref FROM delegation_routing_tenant_overlay "
                "WHERE tenant_id = $1",
                BYOK_TENANT,
            )
            assert [r["secret_ref"] for r in rows] == [second]

    async def test_undeclared_provider_mints_no_route(self) -> None:
        """Ruling 3: a provider with no declared backend gets no route at all.

        Not a route to the nearest platform rung -- that rung carries a HOUSE
        secret_ref, and answering a customer on it is the forbidden outcome.
        """
        async with _provisioned_runner() as (runner, admin_conn, _schema):
            ref = f"cred_{BYOK_TENANT}_cohere_{uuid4().hex[:12]}"
            assert await runner.project_event(
                TOPIC_REGISTERED,
                self._register(ref, provider="cohere"),
                MessageMeta(
                    partition=0, offset=0, fallback_id=ref, topic=TOPIC_REGISTERED
                ),
            )

            assert (
                await admin_conn.fetchval(
                    "SELECT count(*) FROM delegation_routing_tenant_overlay "
                    "WHERE tenant_id = $1",
                    BYOK_TENANT,
                )
                == 0
            )
            # The credential itself is still catalogued and visible to its owner.
            assert (
                await admin_conn.fetchval(
                    "SELECT count(*) FROM tenant_inference_credentials "
                    "WHERE api_key_ref = $1",
                    ref,
                )
                == 1
            )

    async def test_revocation_nulls_the_ref_and_keeps_the_row(self) -> None:
        async with _provisioned_runner() as (runner, admin_conn, _schema):
            ref = f"cred_{BYOK_TENANT}_openrouter_{uuid4().hex[:12]}"
            await runner.project_event(
                TOPIC_REGISTERED,
                self._register(ref),
                MessageMeta(
                    partition=0, offset=0, fallback_id=ref, topic=TOPIC_REGISTERED
                ),
            )
            assert await runner.project_event(
                TOPIC_REVOKED,
                {"tenant_id": BYOK_TENANT, "api_key_ref": ref},
                MessageMeta(
                    partition=0, offset=1, fallback_id=ref, topic=TOPIC_REVOKED
                ),
            )

            row = await admin_conn.fetchrow(
                "SELECT secret_ref, backend_id, provider FROM delegation_routing_tenant_overlay "
                "WHERE tenant_id = $1",
                BYOK_TENANT,
            )
            assert row is not None, (
                "revocation keeps the row as a tombstone, which records which "
                "backend the tenant was pointed at; the reducer reads a row "
                "carrying no usable secret_ref as an ABSENT credential "
                "(OMN-18191), so keeping it cannot hand the tenant a keyless "
                "route"
            )
            assert row["secret_ref"] is None
            assert row["backend_id"]
            assert row["provider"] == "openrouter"

    async def test_a_revoked_route_is_refused_by_the_real_reducer(self) -> None:
        """OMN-18191, over the real write, the real read and the real reducer.

        The defect this pins was invisible to every mock: each half behaved
        exactly as designed. Revocation blanked the ref and kept the row, as
        its own test above asserts. The reducer routed any row it found, as
        its own tests asserted. Only the two composed produced a delegation
        that reached the vendor with no credential attached, which is what the
        C7 chain measured on the onex-lab lane on 2026-09-11.

        So the span is the proof: the credential is registered and then
        withdrawn through the REAL projection against real Postgres, the row
        is read back through ``PostgresReadDatabaseAdapter`` -- the adapter
        ``resolve_tenant_overlay_db()`` builds in the runtime -- and the real
        reducer is asked to route it. A typed refusal is the only acceptable
        answer, and no routing decision may exist for anything to execute.
        """
        import contextlib as _contextlib

        from omnimarket.handlers.routing.customer_key_terminus import (
            CUSTOMER_PROVIDER_KEY_ABSENT_ERROR_CODE,
            CustomerKeyRefusedError,
            EnumCustomerKeyRefusalReason,
            EnumDelegationSurface,
        )
        from omnimarket.nodes.node_delegation_orchestrator.models import (
            ModelDelegationRequest,
        )
        from omnimarket.nodes.node_delegation_routing_reducer.handlers.handler_delegation_routing import (
            delta,
        )
        from omnimarket.projection.postgres_read_database import (
            PostgresReadDatabaseAdapter,
        )
        from omnimarket.routing.tenant_overlay_resolver import (
            resolve_tenant_overlay,
        )

        async with _provisioned_runner() as (runner, _admin_conn, schema):
            ref = f"cred_{BYOK_TENANT}_openrouter_{uuid4().hex[:12]}"
            await runner.project_event(
                TOPIC_REGISTERED,
                self._register(ref),
                MessageMeta(
                    partition=0, offset=0, fallback_id=ref, topic=TOPIC_REGISTERED
                ),
            )
            await runner.project_event(
                TOPIC_REVOKED,
                {"tenant_id": BYOK_TENANT, "api_key_ref": ref},
                MessageMeta(
                    partition=0, offset=1, fallback_id=ref, topic=TOPIC_REVOKED
                ),
            )

            reader = PostgresReadDatabaseAdapter(
                f"{_base_dsn()}?options=-csearch_path%3D{schema}%2Cpublic",
                tenant_id=BYOK_TENANT,
            )
            try:
                overlay = resolve_tenant_overlay(
                    reader, tenant_id=BYOK_TENANT, task_type="code_generation"
                )
            finally:
                with _contextlib.suppress(Exception):
                    reader.close()

            assert overlay is not None, (
                "the tombstoned row must still RESOLVE for this to be the "
                "defect under test: the bug is a row that exists and names no "
                "credential, not a missing row"
            )
            assert overlay.secret_ref is None

            request = ModelDelegationRequest(
                correlation_id=uuid4(),
                prompt="write a function that returns 4",
                task_type="code_generation",
                emitted_at=datetime.now(tz=UTC),
                tenant_id=BYOK_TENANT,
            )
            with pytest.raises(CustomerKeyRefusedError) as excinfo:
                delta(
                    request,
                    tenant_overlay=overlay,
                    surface=EnumDelegationSurface.CLOUD,
                )

            refusal = excinfo.value.refusal
            assert refusal.error_code == CUSTOMER_PROVIDER_KEY_ABSENT_ERROR_CODE
            assert (
                refusal.reason
                is EnumCustomerKeyRefusalReason.NO_PROVIDER_KEY_REGISTERED
            )
            # The refusal names no credential of ours on the way out: the
            # tenant is refused, not quietly moved onto the house ladder.
            assert refusal.attempted_api_key_ref is None
            assert refusal.attempted_api_key_env is None

    async def test_revoke_before_register_never_mints_a_live_route(self) -> None:
        """The OMN-16324 cross-topic race, applied to the route.

        The revoke lands first and writes the credential tombstone; the later
        register must not hand the tenant a working route to a credential they
        already revoked.
        """
        async with _provisioned_runner() as (runner, admin_conn, _schema):
            ref = f"cred_{BYOK_TENANT}_openrouter_{uuid4().hex[:12]}"
            await runner.project_event(
                TOPIC_REVOKED,
                {"tenant_id": BYOK_TENANT, "api_key_ref": ref},
                MessageMeta(
                    partition=0, offset=0, fallback_id=ref, topic=TOPIC_REVOKED
                ),
            )
            await runner.project_event(
                TOPIC_REGISTERED,
                self._register(ref),
                MessageMeta(
                    partition=0, offset=1, fallback_id=ref, topic=TOPIC_REGISTERED
                ),
            )

            revoked_at = await admin_conn.fetchval(
                "SELECT revoked_at FROM tenant_inference_credentials "
                "WHERE api_key_ref = $1",
                ref,
            )
            assert revoked_at is not None, (
                "the late register fills in catalog facts, but must not clear "
                "the tombstone written by the earlier revoke"
            )
            assert (
                await admin_conn.fetchval(
                    "SELECT count(*) FROM delegation_routing_tenant_overlay "
                    "WHERE tenant_id = $1 AND secret_ref IS NOT NULL",
                    BYOK_TENANT,
                )
                == 0
            ), "a revoked credential must never end up behind a live route"

    async def test_the_written_row_resolves_to_cost_tier_tenant_byok(self) -> None:
        """The whole bridge, over real Postgres and the real reducer.

        Reads the row back through ``PostgresReadDatabaseAdapter`` -- the same
        adapter ``resolve_tenant_overlay_db()`` builds in the runtime -- so the
        proof spans the actual write and the actual read, not two fakes that
        agree with each other.
        """
        from omnimarket.nodes.node_delegation_orchestrator.models import (
            ModelDelegationRequest,
        )
        from omnimarket.nodes.node_delegation_routing_reducer.handlers.handler_delegation_routing import (
            delta,
        )
        from omnimarket.projection.postgres_read_database import (
            PostgresReadDatabaseAdapter,
        )
        from omnimarket.routing.tenant_overlay_resolver import (
            resolve_tenant_overlay,
        )

        async with _provisioned_runner() as (runner, _admin_conn, schema):
            ref = f"cred_{BYOK_TENANT}_openrouter_{uuid4().hex[:12]}"
            await runner.project_event(
                TOPIC_REGISTERED,
                self._register(ref),
                MessageMeta(
                    partition=0, offset=0, fallback_id=ref, topic=TOPIC_REGISTERED
                ),
            )

            reader = PostgresReadDatabaseAdapter(
                f"{_base_dsn()}?options=-csearch_path%3D{schema}%2Cpublic",
                tenant_id=BYOK_TENANT,
            )
            try:
                overlay = resolve_tenant_overlay(
                    reader, tenant_id=BYOK_TENANT, task_type="code_generation"
                )
            finally:
                with contextlib.suppress(Exception):
                    reader.close()

            assert overlay is not None, (
                "the row the projection just wrote must resolve for a task type "
                "the sentinel does not name"
            )
            decision = delta(
                ModelDelegationRequest(
                    correlation_id=uuid4(),
                    prompt="write a function that returns 4",
                    task_type="code_generation",
                    emitted_at=datetime.now(tz=UTC),
                    tenant_id=BYOK_TENANT,
                ),
                tenant_overlay=overlay,
            )

            assert decision.cost_tier == "tenant_byok"
            assert decision.api_key_ref == ref
            assert decision.endpoint_url.startswith("https://openrouter.ai/")
            assert decision.route == "byok-openrouter"
            assert decision.provider == "openrouter"


# --- OMN-19985: fingerprint and set_at on real Postgres ---
#
# Failure modes, each with a test below:
#   P1  set_at arrives as ISO text on the bus and the column is TIMESTAMPTZ: an
#       unconverted string would fail the asyncpg bind (the OMN-15905 class);
#   P2  a later event without the fields (the hosted producer sends neither)
#       erases a stored fingerprint and set time;
#   P3  a revoke clears them.

_FINGERPRINT = "0123abcd"
_SET_AT_TEXT = "2026-10-07T07:00:00+00:00"


def _local_registered(ref: str, **extra: Any) -> dict[str, Any]:
    return {
        "tenant_id": LOCAL_INSTALL_TENANT,
        "provider": "openrouter",
        "name": "llm.openrouter.api_key",
        "api_key_ref": ref,
        **extra,
    }


def _meta(ref: str, topic: str) -> MessageMeta:
    return MessageMeta(partition=0, offset=0, fallback_id=ref, topic=topic)


@pytest.mark.integration
class TestRealPostgresFingerprintAndSetAt:
    async def test_p1_registered_stores_a_typed_fingerprint_and_set_time(
        self,
    ) -> None:
        async with _provisioned_runner() as (runner, admin_conn, _schema):
            ref = f"cred_localinstall_openrouter_{uuid4().hex}"
            ok = await runner.project_event(
                TOPIC_REGISTERED,
                _local_registered(ref, fingerprint=_FINGERPRINT, set_at=_SET_AT_TEXT),
                _meta(ref, TOPIC_REGISTERED),
            )
            assert ok is True
            row = await admin_conn.fetchrow(
                "SELECT fingerprint, set_at FROM tenant_inference_credentials "
                "WHERE api_key_ref = $1",
                ref,
            )
            assert row is not None
            assert row["fingerprint"] == _FINGERPRINT
            assert row["set_at"] == datetime(2026, 10, 7, 7, 0, tzinfo=UTC)

    async def test_p2_an_event_without_them_keeps_the_stored_ones(self) -> None:
        async with _provisioned_runner() as (runner, admin_conn, _schema):
            ref = f"cred_localinstall_openrouter_{uuid4().hex}"
            await runner.project_event(
                TOPIC_REGISTERED,
                _local_registered(ref, fingerprint=_FINGERPRINT, set_at=_SET_AT_TEXT),
                _meta(ref, TOPIC_REGISTERED),
            )
            await runner.project_event(
                TOPIC_REGISTERED,
                _local_registered(ref, fingerprint=None, set_at=None),
                _meta(ref, TOPIC_REGISTERED),
            )
            row = await admin_conn.fetchrow(
                "SELECT fingerprint, set_at FROM tenant_inference_credentials "
                "WHERE api_key_ref = $1",
                ref,
            )
            assert row is not None
            assert row["fingerprint"] == _FINGERPRINT
            assert row["set_at"] == datetime(2026, 10, 7, 7, 0, tzinfo=UTC)

    async def test_p3_a_revoke_keeps_them(self) -> None:
        async with _provisioned_runner() as (runner, admin_conn, _schema):
            ref = f"cred_localinstall_openrouter_{uuid4().hex}"
            await runner.project_event(
                TOPIC_REGISTERED,
                _local_registered(ref, fingerprint=_FINGERPRINT, set_at=_SET_AT_TEXT),
                _meta(ref, TOPIC_REGISTERED),
            )
            await runner.project_event(
                TOPIC_REVOKED,
                {"tenant_id": LOCAL_INSTALL_TENANT, "api_key_ref": ref},
                _meta(ref, TOPIC_REVOKED),
            )
            row = await admin_conn.fetchrow(
                "SELECT fingerprint, set_at, revoked_at FROM "
                "tenant_inference_credentials WHERE api_key_ref = $1",
                ref,
            )
            assert row is not None
            assert row["revoked_at"] is not None
            assert row["fingerprint"] == _FINGERPRINT
            assert row["set_at"] == datetime(2026, 10, 7, 7, 0, tzinfo=UTC)


# --- OMN-20991: expires_at on real Postgres ---
#
# Failure modes, each with a test below:
#   E1  expires_at arrives as ISO text on the bus and the column is TIMESTAMPTZ:
#       an unconverted string would fail the asyncpg bind (the OMN-15905 class),
#       and migration 0006 must have created the column;
#   E2  a re-delivery without the field erases a stored expiry date.

_EXPIRES_AT_TEXT = "2027-01-01T00:00:00+00:00"


@pytest.mark.integration
class TestRealPostgresExpiresAt:
    async def test_e1_registered_stores_a_typed_expiry(self) -> None:
        async with _provisioned_runner() as (runner, admin_conn, _schema):
            ref = f"cred_omninode_anthropic_{uuid4().hex}"
            ok = await runner.project_event(
                TOPIC_REGISTERED,
                _local_registered(ref, expires_at=_EXPIRES_AT_TEXT),
                _meta(ref, TOPIC_REGISTERED),
            )
            assert ok is True
            row = await admin_conn.fetchrow(
                "SELECT expires_at FROM tenant_inference_credentials "
                "WHERE api_key_ref = $1",
                ref,
            )
            assert row is not None
            assert row["expires_at"] == datetime(2027, 1, 1, tzinfo=UTC)

    async def test_e2_a_redelivery_without_it_keeps_the_stored_expiry(
        self,
    ) -> None:
        async with _provisioned_runner() as (runner, admin_conn, _schema):
            ref = f"cred_omninode_anthropic_{uuid4().hex}"
            await runner.project_event(
                TOPIC_REGISTERED,
                _local_registered(ref, expires_at=_EXPIRES_AT_TEXT),
                _meta(ref, TOPIC_REGISTERED),
            )
            await runner.project_event(
                TOPIC_REGISTERED,
                _local_registered(ref, expires_at=None),
                _meta(ref, TOPIC_REGISTERED),
            )
            row = await admin_conn.fetchrow(
                "SELECT expires_at FROM tenant_inference_credentials "
                "WHERE api_key_ref = $1",
                ref,
            )
            assert row is not None
            assert row["expires_at"] == datetime(2027, 1, 1, tzinfo=UTC)


# --- OMN-20992: the router chooses among the pool on real Postgres ---
#
# Failure modes:
#   K1  the catalog read through the runtime's read adapter returns expires_at
#       in a type the selection cannot compare, or the read is refused, so the
#       pool silently degrades to the overlay's one key;
#   K2  an expired key in the pool is chosen.


@pytest.mark.integration
class TestRealPostgresKeyPoolSelection:
    async def test_k1_k2_live_keys_spread_and_the_expired_key_is_never_chosen(
        self,
    ) -> None:
        from omnimarket.projection.postgres_read_database import (
            PostgresReadDatabaseAdapter,
        )
        from omnimarket.routing.tenant_overlay_resolver import (
            resolve_tenant_overlay,
        )

        async with _provisioned_runner() as (runner, _admin_conn, schema):
            live = [f"cred_{BYOK_TENANT}_openrouter_{uuid4().hex}" for _ in range(3)]
            lapsed = f"cred_{BYOK_TENANT}_openrouter_{uuid4().hex}"
            for offset, ref in enumerate([*live, lapsed]):
                await runner.project_event(
                    TOPIC_REGISTERED,
                    {
                        "tenant_id": BYOK_TENANT,
                        "provider": "openrouter",
                        # OMN-26730: a later registration under the same name replaces the
                        # earlier one, so keys that spread together carry their own names.
                        "name": f"pool-key-{offset}",
                        "api_key_ref": ref,
                        "expires_at": (
                            "2001-01-01T00:00:00+00:00"
                            if ref == lapsed
                            else "2099-01-01T00:00:00+00:00"
                        ),
                    },
                    MessageMeta(
                        partition=0,
                        offset=offset,
                        fallback_id=ref,
                        topic=TOPIC_REGISTERED,
                    ),
                )

            reader = PostgresReadDatabaseAdapter(
                f"{_base_dsn()}?options=-csearch_path%3D{schema}%2Cpublic",
                tenant_id=BYOK_TENANT,
            )
            try:
                chosen = set()
                for i in range(60):
                    overlay = resolve_tenant_overlay(
                        reader,
                        tenant_id=BYOK_TENANT,
                        task_type="code_generation",
                        selector_key=f"corr-{i}",
                    )
                    assert overlay is not None
                    chosen.add(overlay.secret_ref)
            finally:
                with contextlib.suppress(Exception):
                    reader.close()

            # The overlay row names the LAST registration (the lapsed key);
            # selection must route around it to the live pool.
            assert chosen == set(live)


_MIRROR_MIGRATION = (
    Path(__file__).resolve().parents[1]
    / "src"
    / "omnimarket"
    / "nodes"
    / "node_projection_tenant_registry"
    / "migrations"
    / "0000_create_tenant_registry_mirror.sql"
)


@pytest.mark.integration
@pytest.mark.asyncio
async def test_a_slug_registration_is_stored_and_read_under_the_tenant_uuid() -> None:
    """OMN-26594: a registration by slug lands on the UUID row the router reads.

    The mirror maps the slug to the UUID; the catalog and overlay rows are
    written under the UUID, a second registration replaces the first on that
    one row, and no row exists under the slug.
    """
    slug = "omn26594-slug-tenant"
    async with _provisioned_runner() as (runner, conn, _schema):
        await conn.execute(
            for_isolated_schema(_MIRROR_MIGRATION.read_text(encoding="utf-8"))
        )
        await conn.execute(
            "INSERT INTO tenant_registry_mirror (tenant_slug, tenant_uuid, status) "
            "VALUES ($1, $2::uuid, 'active')",
            slug,
            BYOK_TENANT,
        )
        for offset, model in enumerate(["vendor/first", "vendor/second"]):
            ref = f"cred_{slug}_openrouter_{offset}"
            assert await runner.project_event(
                TOPIC_REGISTERED,
                {
                    "tenant_id": slug,
                    "provider": "openrouter",
                    "name": "slug-key",
                    "api_key_ref": ref,
                    "metadata": {"model": model},
                },
                MessageMeta(
                    partition=0,
                    offset=offset,
                    fallback_id=f"slug-{offset}",
                    topic=TOPIC_REGISTERED,
                ),
            )
        overlay = await conn.fetch(
            "SELECT tenant_id, model_name, secret_ref "
            "FROM delegation_routing_tenant_overlay"
        )
        assert [dict(row) for row in overlay] == [
            {
                "tenant_id": BYOK_TENANT,
                "model_name": "vendor/second",
                "secret_ref": f"cred_{slug}_openrouter_1",
            }
        ]
        catalog = await conn.fetch(
            "SELECT DISTINCT tenant_id FROM tenant_inference_credentials"
        )
        assert [row["tenant_id"] for row in catalog] == [BYOK_TENANT]
