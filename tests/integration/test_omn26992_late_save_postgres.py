# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""An older key save that arrives late, on real Postgres (OMN-26992 AC16).

The failure modes of ``tests/unit/delegation/test_omn26992_late_save_route.py``
on both Postgres writers, and the two that only a real server shows:

  L8  the older save is checked before the newer one is stored and written
      after it: a check that reads the statement's own snapshot misses the
      newer save and the route goes back;
  L9  the newer save meets an older one that was written meanwhile, and gives up
      instead of writing its route;
  L12 a late save publishes a route it did not write, so every reader of the
      state topic gets it.

L13 to L15 of the unit file are here on the Postgres writers too.

The database is the one the real-Postgres write-path suite provisions, from the
INTEGRATION_POSTGRES_* settings, or a throwaway server when none is given.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from typing import Any
from unittest.mock import AsyncMock

import asyncpg
import pytest

from omnimarket.nodes.node_projection_tenant_credentials.handlers.handler_tenant_credentials_store import (
    apply_credential_registered,
    apply_credential_revoked,
)
from omnimarket.projection.postgres_sync_database import PostgresSyncProjectionAdapter
from omnimarket.projection.runner import MessageMeta
from tests.test_omn16316_real_postgres_tenant_credentials_write_path import (
    BYOK_TENANT,
    TOPIC_REGISTERED,
    TOPIC_REVOKED,
    _base_dsn,
    _provisioned_runner,
)

pytestmark = pytest.mark.asyncio

_OLD_URL = "https://api.anthropic.com/v1/chat/completions"
_NEW_URL = "https://api.anthropic.com/v1/messages"
_DRIVERS = pytest.mark.parametrize("driver", ["async", "sync"])

Send = Callable[[str, dict[str, Any]], Awaitable[None]]


def _save(ref: str, revision: int | None, **extra: Any) -> dict[str, Any]:
    old = ref.endswith("old")
    fields: dict[str, Any] = {
        "tenant_id": BYOK_TENANT,
        "provider": "anthropic",
        "name": ref,
        "api_key_ref": ref,
        "models": [f"{ref}-model"],
        "metadata": {"plan": "api" if old else "api_native"},
    }
    if revision is not None:
        fields |= {"key_slot": "provider", "winner_revision": revision}
    return fields | extra


_OLD = _save("old", 1)
_NEW = _save("new", 2)


def _sender(runner: Any, schema: str, driver: str) -> Send:
    offset = 0

    async def send(topic: str, event: dict[str, Any]) -> None:
        nonlocal offset
        if driver == "sync":
            apply = (
                apply_credential_registered
                if topic == TOPIC_REGISTERED
                else apply_credential_revoked
            )
            store = PostgresSyncProjectionAdapter(_base_dsn(), schema=schema)
            await asyncio.to_thread(apply, event, store)
            return
        offset += 1
        assert await runner.project_event(
            topic,
            event,
            MessageMeta(
                partition=0, offset=offset, fallback_id=f"late-{offset}", topic=topic
            ),
        )

    return send


async def _route(conn: asyncpg.Connection) -> tuple[Any, ...]:
    row = await conn.fetchrow(
        "SELECT secret_ref, endpoint_url, models FROM delegation_routing_tenant_overlay "
        "WHERE tenant_id = $1",
        BYOK_TENANT,
    )
    assert row is not None
    return row["secret_ref"], row["endpoint_url"], json.loads(row["models"])


async def _key(conn: asyncpg.Connection, ref: str) -> tuple[Any, ...]:
    row = await conn.fetchrow(
        "SELECT winner_revision, models FROM tenant_inference_credentials "
        "WHERE api_key_ref = $1",
        ref,
    )
    assert row is not None
    return row["winner_revision"], json.loads(row["models"] or "null")


async def _store_new_key_only(conn: asyncpg.Connection) -> None:
    """The newer save stored its key and failed before its route."""
    await conn.execute(
        "INSERT INTO tenant_inference_credentials (api_key_ref, tenant_id, name, "
        "provider, created_at, key_slot, winner_revision) "
        "VALUES ('new', $1, 'new', 'anthropic', NOW(), 'provider', 2)",
        BYOK_TENANT,
    )


@pytest.fixture(autouse=True)
def _no_broker(monkeypatch: pytest.MonkeyPatch) -> None:
    """These tests need Postgres only; conftest would name the shared dev broker."""
    for name in ("KAFKA_BOOTSTRAP_SERVERS", "KAFKA_BROKER", "KAFKA_BROKERS"):
        monkeypatch.delenv(name, raising=False)


@_DRIVERS
@pytest.mark.parametrize(
    "events", [(_NEW, _OLD), (_NEW, _OLD, _OLD), (_OLD, _NEW, _OLD), (_OLD, _NEW)]
)
@pytest.mark.integration
async def test_the_newer_route_stands_in_every_order(
    driver: str, events: tuple[dict[str, Any], ...]
) -> None:
    async with _provisioned_runner() as (runner, conn, schema):
        send = _sender(runner, schema, driver)
        for event in events:
            await send(TOPIC_REGISTERED, event)
        assert await _route(conn) == ("new", _NEW_URL, ["new-model"])
        # Neither revision moved, and the older key keeps its own models.
        assert await _key(conn, "new") == (2, ["new-model"])
        assert await _key(conn, "old") == (1, ["old-model"])


@pytest.mark.integration
@_DRIVERS
async def test_a_repeated_save_without_a_revision_leaves_the_route(driver: str) -> None:
    before_revisions = _save("old", None)
    async with _provisioned_runner() as (runner, conn, schema):
        send = _sender(runner, schema, driver)
        for event in (before_revisions, _NEW, before_revisions):
            await send(TOPIC_REGISTERED, event)
        assert await _route(conn) == ("new", _NEW_URL, ["new-model"])


@pytest.mark.integration
@_DRIVERS
async def test_an_undone_newer_save_gives_the_route_to_the_older_one(
    driver: str,
) -> None:
    async with _provisioned_runner() as (runner, conn, schema):
        send = _sender(runner, schema, driver)
        await send(TOPIC_REGISTERED, _NEW)
        await send(TOPIC_REVOKED, _NEW)
        await send(TOPIC_REGISTERED, _OLD)
        assert await _route(conn) == ("old", _OLD_URL, ["old-model"])


@pytest.mark.integration
@_DRIVERS
async def test_an_expired_newer_key_still_holds_the_route(driver: str) -> None:
    async with _provisioned_runner() as (runner, conn, schema):
        send = _sender(runner, schema, driver)
        # L16: the check of the newer save skips expired keys, so the replaced
        # key gets the route back.
        await send(TOPIC_REGISTERED, _NEW | {"expires_at": "2026-01-01T00:00:00Z"})
        assert await conn.fetchval(
            "SELECT expires_at < NOW() FROM tenant_inference_credentials "
            "WHERE api_key_ref = 'new'"
        )
        await send(TOPIC_REGISTERED, _OLD)
        assert await _route(conn) == ("new", _NEW_URL, ["new-model"])


@pytest.mark.integration
@_DRIVERS
@pytest.mark.parametrize(
    "newer",
    [{"bound_host": "h200"}, {"workspace_id": "wrkspc_new"}],
    ids=["l17-bound", "l19-workspace"],
)
async def test_a_late_older_save_leaves_a_newer_bound_or_workspace_key_its_route(
    newer: dict[str, str], driver: str
) -> None:
    async with _provisioned_runner() as (runner, conn, schema):
        send = _sender(runner, schema, driver)
        await send(TOPIC_REGISTERED, _save("new", 2, **newer))
        await send(TOPIC_REGISTERED, _OLD)
        assert await _route(conn) == ("new", _NEW_URL, ["new-model"])
        # The older key keeps its own models for the case of an undone save.
        assert await _key(conn, "old") == (1, ["old-model"])


@pytest.mark.integration
@_DRIVERS
async def test_a_company_without_a_route_gets_the_older_one(driver: str) -> None:
    async with _provisioned_runner() as (runner, conn, schema):
        send = _sender(runner, schema, driver)
        # L10: the newer save stored its key and failed before its route.
        await _store_new_key_only(conn)
        await send(TOPIC_REGISTERED, _OLD)
        assert await _route(conn) == ("old", _OLD_URL, ["old-model"])
        await send(TOPIC_REGISTERED, _NEW)
        assert await _route(conn) == ("new", _NEW_URL, ["new-model"])


@pytest.mark.integration
@_DRIVERS
async def test_a_late_save_leaves_an_emptied_route_empty(driver: str) -> None:
    async with _provisioned_runner() as (runner, conn, schema):
        send = _sender(runner, schema, driver)
        # L14: another provider took the route and was revoked.
        other = _save("other", None, provider="openai", metadata={})
        await send(TOPIC_REGISTERED, _NEW)
        await send(TOPIC_REGISTERED, other)
        await send(TOPIC_REVOKED, other)
        assert (await _route(conn))[0] is None
        await send(TOPIC_REGISTERED, _OLD)
        secret_ref, endpoint_url, _models = await _route(conn)
        assert secret_ref is None
        assert endpoint_url != _OLD_URL
        # What the customer does: save the key again.
        await send(TOPIC_REGISTERED, _save("newest", 3))
        assert await _route(conn) == ("newest", _NEW_URL, ["newest-model"])


@pytest.mark.integration
@_DRIVERS
async def test_the_right_version_does_not_give_an_older_save_the_route(
    driver: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    async with _provisioned_runner() as (runner, conn, schema):
        send = _sender(runner, schema, driver)
        await send(TOPIC_REGISTERED, _NEW)
        version = await conn.fetchval(
            "SELECT version FROM delegation_routing_tenant_overlay WHERE tenant_id = $1",
            BYOK_TENANT,
        )
        # L15
        await send(TOPIC_REGISTERED, _OLD | {"expected_version": version})
        assert await _route(conn) == ("new", _NEW_URL, ["new-model"])
        assert "a newer save of the same key slot" in caplog.text
        assert "version_conflict" not in caplog.text
        # The control: a version that is wrong is still reported as one.
        wrong = _save("newest", 3, expected_version=version + 5)
        await send(TOPIC_REGISTERED, wrong)
        assert "credential_models_version_conflict" in caplog.text


@pytest.mark.integration
async def test_a_stop_after_the_refused_route_write_loses_no_models(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with _provisioned_runner() as (runner, conn, schema):
        send = _sender(runner, schema, "sync")
        await send(TOPIC_REGISTERED, _NEW)
        write = PostgresSyncProjectionAdapter.replace_credential_route

        def then_stop(store: PostgresSyncProjectionAdapter, plan: Any) -> Any:
            write(store, plan)
            raise RuntimeError("stopped")

        # L13
        monkeypatch.setattr(
            PostgresSyncProjectionAdapter, "replace_credential_route", then_stop
        )
        with pytest.raises(RuntimeError, match="stopped"):
            await send(TOPIC_REGISTERED, _OLD)
        assert await _key(conn, "old") == (1, ["old-model"])
        assert await _route(conn) == ("new", _NEW_URL, ["new-model"])


@pytest.mark.integration
async def test_a_late_save_publishes_its_key_and_no_route() -> None:
    async with _provisioned_runner() as (runner, _conn, schema):
        send = _sender(runner, schema, "async")
        published = AsyncMock(return_value=True)
        runner.publish_snapshot_delta = published

        def rows(table: str) -> list[dict[str, Any]]:
            return [
                call.kwargs["row"]
                for call in published.await_args_list
                if call.args[0].table == table
            ]

        await send(TOPIC_REGISTERED, _NEW)
        # The control: a save that takes the route publishes it.
        routes = rows("delegation_routing_tenant_overlay")
        assert [row["secret_ref"] for row in routes] == ["new"]
        published.reset_mock()
        await send(TOPIC_REGISTERED, _OLD)
        assert rows("delegation_routing_tenant_overlay") == []
        keys = rows("tenant_inference_credentials")
        assert keys
        assert {row["api_key_ref"] for row in keys} == {"old"}
        assert all(row["models"] == ["old-model"] for row in keys if "models" in row)


async def _until_blocked(conn: asyncpg.Connection) -> None:
    """Return once a writer waits on a lock that this test holds."""
    pid = await conn.fetchval("SELECT pg_backend_pid()")
    for _ in range(200):
        if await conn.fetchval(
            "SELECT EXISTS (SELECT 1 FROM pg_locks "
            "WHERE NOT granted AND $1 = ANY(pg_blocking_pids(pid)))",
            pid,
        ):
            return
        await asyncio.sleep(0.05)
    raise AssertionError("the arriving save never waited for the other one")


async def _store_other(conn: asyncpg.Connection, other: dict[str, Any]) -> None:
    """The other save's two rows, as its writer stores them, with that writer's lock."""
    await conn.execute(
        "SELECT pg_advisory_xact_lock(hashtextextended($1, 0))",
        f"credential-route:{BYOK_TENANT}",
    )
    await conn.execute(
        "INSERT INTO tenant_inference_credentials (api_key_ref, tenant_id, name, "
        "provider, created_at, key_slot, winner_revision, models) "
        "VALUES ($1, $2, $1, 'anthropic', NOW(), 'provider', $3, $4::JSONB)",
        other["api_key_ref"],
        BYOK_TENANT,
        other["winner_revision"],
        json.dumps(other["models"]),
    )
    await conn.execute(
        "INSERT INTO delegation_routing_tenant_overlay (tenant_id, task_type, "
        "backend_id, provider, endpoint_url, model_name, secret_ref, models, version) "
        "VALUES ($1, '*', 'other', 'anthropic', $2, $3, $4, $5::JSONB, 1) "
        "ON CONFLICT (tenant_id, task_type) DO UPDATE SET "
        "provider = EXCLUDED.provider, endpoint_url = EXCLUDED.endpoint_url, "
        "secret_ref = EXCLUDED.secret_ref, models = EXCLUDED.models, "
        "version = delegation_routing_tenant_overlay.version + 1",
        BYOK_TENANT,
        _NEW_URL if other is _NEW else _OLD_URL,
        other["models"][0],
        other["api_key_ref"],
        json.dumps(other["models"]),
    )


@pytest.mark.integration
@_DRIVERS
@pytest.mark.parametrize("routed", [True, False], ids=["routed", "first-route"])
@pytest.mark.parametrize("arriving", [_OLD, _NEW], ids=["l8-older", "l9-newer"])
async def test_two_saves_at_the_same_moment_end_on_the_newer_one(
    arriving: dict[str, Any], routed: bool, driver: str
) -> None:
    """The arriving save cannot see the other one yet, waits for it, and goes on."""
    async with _provisioned_runner() as (runner, conn, schema):
        send = _sender(runner, schema, driver)
        if routed:
            earlier = _save("first", None, provider="openai", metadata={})
            await send(TOPIC_REGISTERED, earlier)
        async with conn.transaction():
            await _store_other(conn, _NEW if arriving is _OLD else _OLD)
            writing = asyncio.create_task(send(TOPIC_REGISTERED, arriving))
            await _until_blocked(conn)
        await asyncio.wait_for(writing, timeout=20)
        assert await _route(conn) == ("new", _NEW_URL, ["new-model"])
        assert await _key(conn, "old") == (1, ["old-model"])
