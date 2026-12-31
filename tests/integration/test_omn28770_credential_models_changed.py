# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A models-only change of a saved provider key (OMN-28770).

Real PostgreSQL through the deployed asyncpg writer, and the local SQLite store,
for the same cases. The change replaces the key's model list, raises the key's
version only when ``expected_version`` matches it, updates a route that is on
that key and never moves a route.

The database is the one the INTEGRATION_POSTGRES_* settings name, or a
throwaway cluster the sibling write-path suite starts.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.nodes.node_projection_tenant_credentials.handlers.handler_credential_models_change import (
    HandlerCredentialModelsChange,
)
from omnimarket.nodes.node_projection_tenant_credentials.handlers.handler_tenant_credentials_store import (
    CREDENTIALS_TABLE,
    OVERLAY_TABLE,
    HandlerHostKeyList,
    apply_credential_registered,
    apply_credential_revoked,
)
from omnimarket.projection.credential_publisher import ModelCredentialRevokedEvent
from omnimarket.projection.postgres_sync_database import PostgresSyncProjectionAdapter
from omnimarket.projection.runner import MessageMeta
from omnimarket.projection.sqlite_database import SqliteDatabaseAdapter
from tests.test_omn16316_real_postgres_tenant_credentials_write_path import (
    BYOK_TENANT,
    HOUSE_TENANT,
    TOPIC_REGISTERED,
    TOPIC_REVOKED,
    _base_dsn,
    _provisioned_runner,
)

pytestmark = pytest.mark.integration

TOPIC_CHANGED = "onex.evt.omnimarket.credential-models-changed.v1"
_KEY_A = "cred_key_a"
_KEY_B = "cred_key_b"
apply_credential_models_changed = HandlerCredentialModelsChange().apply


def _registered(ref: str, models: list[str]) -> dict[str, Any]:
    return {
        "tenant_id": BYOK_TENANT,
        "provider": "openrouter",
        "name": ref,
        "api_key_ref": ref,
        "models": models,
    }


def _changed(ref: str, models: list[str], version: int, **extra: Any) -> dict[str, Any]:
    return {
        "tenant_id": BYOK_TENANT,
        "provider": "openrouter",
        "api_key_ref": ref,
        "models": models,
        "expected_version": version,
        **extra,
    }


def _decoded(value: object) -> object:
    return json.loads(value) if isinstance(value, str) else value


class _Pg:
    """Drive the deployed writer and read the two tables back."""

    def __init__(self, runner: Any, conn: Any) -> None:
        self.runner, self.conn, self.offset = runner, conn, 0

    async def send(self, topic: str, payload: dict[str, Any]) -> None:
        self.offset += 1
        meta = MessageMeta(
            partition=0,
            offset=self.offset,
            fallback_id=f"m{self.offset}",
            topic=topic,
        )
        assert await self.runner.project_event(topic, dict(payload), meta) is True

    async def key(self, ref: str) -> tuple[object, int]:
        row = await self.conn.fetchrow(
            "SELECT models, version FROM tenant_inference_credentials "
            "WHERE api_key_ref = $1",
            ref,
        )
        return _decoded(row["models"]), row["version"]

    async def route(self) -> dict[str, Any]:
        row = await self.conn.fetchrow(
            "SELECT secret_ref, model_name, models, version "
            "FROM delegation_routing_tenant_overlay WHERE tenant_id = $1",
            BYOK_TENANT,
        )
        return {**dict(row), "models": _decoded(row["models"])}


@pytest.mark.integration
@pytest.mark.asyncio
async def test_published_event_replaces_models_and_raises_the_version() -> None:
    """AC1: one event off the wire changes the stored models of that key."""
    async with _provisioned_runner() as (runner, conn, _schema):
        pg = _Pg(runner, conn)
        await pg.send(TOPIC_REGISTERED, _registered(_KEY_A, ["vendor/a"]))
        _, before = await pg.key(_KEY_A)
        assert TOPIC_CHANGED in runner.subscribe_topics

        wire = json.dumps(_changed(_KEY_A, ["vendor/b", "vendor/c"], before)).encode()
        await pg.send(TOPIC_CHANGED, json.loads(wire))

        assert await pg.key(_KEY_A) == (["vendor/b", "vendor/c"], before + 1)


@pytest.mark.integration
@pytest.mark.asyncio
async def test_stale_version_leaves_the_key_and_route_as_they_were() -> None:
    """AC2: a stale version, and a second delivery of one event, change nothing."""
    async with _provisioned_runner() as (runner, conn, _schema):
        pg = _Pg(runner, conn)
        await pg.send(TOPIC_REGISTERED, _registered(_KEY_A, ["vendor/a"]))
        _, version = await pg.key(_KEY_A)

        for stale in (version + 1, version - 1 or version + 2):
            await pg.send(TOPIC_CHANGED, _changed(_KEY_A, ["vendor/x"], stale))
        assert await pg.key(_KEY_A) == (["vendor/a"], version)
        assert (await pg.route())["models"] == ["vendor/a"]

        event = _changed(_KEY_A, ["vendor/b"], version)
        await pg.send(TOPIC_CHANGED, event)
        route = await pg.route()
        await pg.send(TOPIC_CHANGED, event)
        assert await pg.key(_KEY_A) == (["vendor/b"], version + 1)
        assert await pg.route() == route


@pytest.mark.integration
@pytest.mark.asyncio
async def test_change_of_another_key_never_moves_the_route() -> None:
    """AC3: keys A and B, route on B, a change for A; the route is still on B."""
    async with _provisioned_runner() as (runner, conn, _schema):
        pg = _Pg(runner, conn)
        await pg.send(TOPIC_REGISTERED, _registered(_KEY_A, ["vendor/a"]))
        await pg.send(TOPIC_REGISTERED, _registered(_KEY_B, ["vendor/b"]))
        route = await pg.route()
        assert route["secret_ref"] == _KEY_B
        _, version_a = await pg.key(_KEY_A)

        await pg.send(TOPIC_CHANGED, _changed(_KEY_A, ["vendor/a2"], version_a))
        assert await pg.key(_KEY_A) == (["vendor/a2"], version_a + 1)
        assert await pg.route() == route

        await conn.execute(
            "INSERT INTO delegation_routing_tenant_overlay (tenant_id, task_type, "
            "backend_id, endpoint_url, model_name, secret_ref, created_at, "
            "updated_at) VALUES ($1, '*', 'b', 'u', 'vendor/other', $2, NOW(), NOW())",
            HOUSE_TENANT,
            _KEY_B,
        )
        _, version_b = await pg.key(_KEY_B)
        await pg.send(
            TOPIC_CHANGED, _changed(_KEY_B, ["vendor/b2", "vendor/b3"], version_b)
        )
        moved = await pg.route()
        assert moved == {
            "secret_ref": _KEY_B,
            "model_name": "vendor/b2",
            "models": ["vendor/b2", "vendor/b3"],
            "version": route["version"] + 1,
        }
        foreign = await conn.fetchrow(
            "SELECT model_name, version FROM delegation_routing_tenant_overlay "
            "WHERE tenant_id = $1",
            HOUSE_TENANT,
        )
        assert tuple(foreign) == ("vendor/other", 1)


@pytest.mark.integration
@pytest.mark.asyncio
async def test_refused_changes_write_nothing() -> None:
    """Another tenant, another provider, an unknown or revoked key, bad input."""
    async with _provisioned_runner() as (runner, conn, _schema):
        pg = _Pg(runner, conn)
        routed: list[str] = []

        async def to_dlq(data: Any, reason: str, meta: Any) -> bool:
            assert "not-a-real-value" not in f"{data}{reason}"
            routed.append(reason)
            return True

        runner._route_malformed_to_dlq = to_dlq
        await pg.send(TOPIC_REGISTERED, _registered(_KEY_A, ["vendor/a"]))
        _, version = await pg.key(_KEY_A)
        good = _changed(_KEY_A, ["vendor/x"], version)

        for payload in (
            {**good, "tenant_id": HOUSE_TENANT},
            {**good, "provider": "anthropic"},
            {**good, "api_key_ref": "cred_unknown"},
        ):
            await pg.send(TOPIC_CHANGED, payload)
        assert routed == []

        bad = [
            {},
            {k: v for k, v in good.items() if k != "models"},
            {**good, "tenant_id": ""},
            {**good, "provider": ""},
            {**good, "api_key_ref": ""},
            {**good, "models": []},
            {**good, "models": None},
            {**good, "models": ["vendor/x", "vendor/x"]},
            {**good, "models": ["  "]},
            {**good, "models": ["m" * 201]},
            {**good, "expected_version": None},
            {**good, "expected_version": 0},
            {**good, "expected_version": str(version)},
            {**good, "expected_version": True},
            {**good, "api_key": "not-a-real-value"},
        ]
        for payload in bad:
            await pg.send(TOPIC_CHANGED, payload)
        assert len(routed) == len(bad)

        assert await pg.key(_KEY_A) == (["vendor/a"], version)
        assert (
            await conn.fetchval("SELECT count(*) FROM tenant_inference_credentials")
            == 1
        )

        await pg.send(TOPIC_REVOKED, {"tenant_id": BYOK_TENANT, "api_key_ref": _KEY_A})
        _, revoked_version = await pg.key(_KEY_A)
        await pg.send(TOPIC_CHANGED, {**good, "expected_version": revoked_version})
        assert await pg.key(_KEY_A) == (["vendor/a"], revoked_version)
        assert (await pg.route())["secret_ref"] is None


@pytest.mark.integration
@pytest.mark.asyncio
async def test_database_error_is_raised_so_the_event_is_delivered_again() -> None:
    """A failed write is never acknowledged as applied."""
    async with _provisioned_runner() as (runner, conn, _schema):
        pg = _Pg(runner, conn)
        await pg.send(TOPIC_REGISTERED, _registered(_KEY_A, ["vendor/a"]))
        _, version = await pg.key(_KEY_A)
        await conn.execute("DROP TABLE delegation_routing_tenant_overlay")
        with pytest.raises(Exception, match="delegation_routing_tenant_overlay"):
            await pg.send(TOPIC_CHANGED, _changed(_KEY_A, ["vendor/b"], version))
        assert await pg.key(_KEY_A) == (["vendor/a"], version)


@pytest.mark.integration
@pytest.mark.asyncio
async def test_two_changes_at_one_version_apply_exactly_one() -> None:
    async with _provisioned_runner() as (runner, conn, _schema):
        pg = _Pg(runner, conn)
        await pg.send(TOPIC_REGISTERED, _registered(_KEY_A, ["vendor/a"]))
        _, version = await pg.key(_KEY_A)
        await asyncio.gather(
            pg.send(TOPIC_CHANGED, _changed(_KEY_A, ["vendor/b"], version)),
            pg.send(TOPIC_CHANGED, _changed(_KEY_A, ["vendor/c"], version)),
        )
        models, after = await pg.key(_KEY_A)
        assert after == version + 1
        assert models in (["vendor/b"], ["vendor/c"])
        assert (await pg.route())["models"] == models


def _snapshot(db: Any) -> dict[str, list[dict[str, object]]]:
    keys = {
        CREDENTIALS_TABLE: ("api_key_ref", "models", "version", "revoked_at"),
        OVERLAY_TABLE: ("secret_ref", "model_name", "models", "version"),
    }
    out: dict[str, list[dict[str, object]]] = {}
    for table, columns in keys.items():
        rows = [
            {
                column: (
                    row[column] is not None
                    if column == "revoked_at"
                    else (_decoded(row[column]) if column == "models" else row[column])
                )
                for column in columns
            }
            for row in db.query(table)
        ]
        out[table] = sorted(rows, key=json.dumps)
    return out


# (kind, payload); version 1 is a freshly registered key's catalog row version
# after its route write recorded its models.
def _cases(version: int) -> list[tuple[str, dict[str, Any]]]:
    return [
        ("changed", _changed(_KEY_A, ["vendor/a2"], version + 5)),
        ("changed", _changed(_KEY_A, ["vendor/a2"], version)),
        ("changed", _changed(_KEY_A, ["vendor/a3"], version)),
        ("changed", _changed(_KEY_B, ["vendor/b2", "vendor/b3"], version)),
        ("changed", _changed("cred_unknown", ["vendor/z"], version)),
        ("changed", {**_changed(_KEY_B, ["vendor/z"], version + 1), "provider": "x"}),
        (
            "changed",
            {**_changed(_KEY_B, ["vendor/z"], version + 1), "tenant_id": HOUSE_TENANT},
        ),
        ("revoked", {"tenant_id": BYOK_TENANT, "api_key_ref": _KEY_B}),
        ("changed", _changed(_KEY_B, ["vendor/z"], version + 2)),
    ]


@pytest.mark.integration
@pytest.mark.asyncio
async def test_database_writer_local_store_and_sync_store_hold_the_same_rows(
    tmp_path: Path,
) -> None:
    """AC4: one parity test over the cases of AC1 to AC3, on every store."""
    seed = [_registered(_KEY_A, ["vendor/a"]), _registered(_KEY_B, ["vendor/b"])]

    def apply_all(db: Any) -> dict[str, list[dict[str, object]]]:
        for payload in seed:
            apply_credential_registered(dict(payload), db)
        [first] = db.query(CREDENTIALS_TABLE, {"api_key_ref": _KEY_A})
        for kind, payload in _cases(int(first["version"])):
            apply = (
                apply_credential_revoked
                if kind == "revoked"
                else apply_credential_models_changed
            )
            apply(dict(payload), db)
        return _snapshot(db)

    local = apply_all(SqliteDatabaseAdapter(tmp_path / "parity.sqlite"))

    async with _provisioned_runner() as (runner, conn, schema):
        pg = _Pg(runner, conn)
        for payload in seed:
            await pg.send(TOPIC_REGISTERED, payload)
        _, version = await pg.key(_KEY_A)
        for kind, payload in _cases(version):
            topic = TOPIC_REVOKED if kind == "revoked" else TOPIC_CHANGED
            await pg.send(topic, payload)
        adapter = PostgresSyncProjectionAdapter(_base_dsn(), schema=schema)
        written = await asyncio.to_thread(_snapshot, adapter)

    async with _provisioned_runner() as (_runner, _conn, schema):
        adapter = PostgresSyncProjectionAdapter(_base_dsn(), schema=schema)
        sync = await asyncio.to_thread(apply_all, adapter)

    assert local == written == sync
    by_ref = {row["api_key_ref"]: row for row in local[CREDENTIALS_TABLE]}
    assert by_ref[_KEY_A]["models"] == ["vendor/a2"]
    assert by_ref[_KEY_B]["models"] == ["vendor/b2", "vendor/b3"]


def test_local_store_refuses_bad_input_and_writes_nothing(tmp_path: Path) -> None:
    db = SqliteDatabaseAdapter(tmp_path / "bad.sqlite")
    apply_credential_registered(_registered(_KEY_A, ["vendor/a"]), db)
    before = _snapshot(db)
    for payload in (
        _changed(_KEY_A, [], 1),
        _changed(_KEY_A, ["vendor/b"], 0),
        {**_changed(_KEY_A, ["vendor/b"], 1), "api_key": "not-a-real-value"},
        {},
    ):
        with pytest.raises(ValueError, match=r"validation error|secret-shaped|models"):
            apply_credential_models_changed(payload, db)
    assert _snapshot(db) == before


def test_local_store_change_stays_inside_its_tenant(tmp_path: Path) -> None:
    """A route of another tenant that names the same reference is not written."""
    db = SqliteDatabaseAdapter(tmp_path / "tenant.sqlite")
    apply_credential_registered(_registered(_KEY_A, ["vendor/a"]), db)
    with sqlite3.connect(tmp_path / "tenant.sqlite") as conn:
        conn.execute(
            "INSERT INTO delegation_routing_tenant_overlay (tenant_id, task_type, "
            "backend_id, endpoint_url, model_name, secret_ref, created_at, updated_at) "
            "VALUES (?, '*', 'b', 'u', 'vendor/other', ?, 'then', 'then')",
            (HOUSE_TENANT, _KEY_A),
        )
    [key] = db.query(CREDENTIALS_TABLE, {"api_key_ref": _KEY_A})
    change = _changed(_KEY_A, ["vendor/b"], int(key["version"]))
    assert apply_credential_models_changed(change, db) is True
    [foreign] = db.query(OVERLAY_TABLE, {"tenant_id": HOUSE_TENANT})
    assert (foreign["model_name"], foreign["version"]) == ("vendor/other", 1)


def test_a_store_without_the_atomic_write_is_refused() -> None:
    with pytest.raises(TypeError, match="atomic models change"):
        apply_credential_models_changed(_changed(_KEY_A, ["vendor/b"], 1), object())


def test_contract_routes_the_change_topic_to_the_runtime_writer() -> None:
    contract = yaml.safe_load(
        (
            Path(__file__).resolve().parents[2]
            / "src/omnimarket/nodes/node_projection_tenant_credentials/contract.yaml"
        ).read_text(encoding="utf-8")
    )
    [entry] = [
        entry
        for entry in contract["handler_routing"]["handlers"]
        if entry["topic"] == TOPIC_CHANGED
    ]
    assert entry["handler"]["name"] == "TenantCredentialsProjectionWriter"
    assert TOPIC_CHANGED in contract["event_bus"]["subscribe_topics"]
    assert TOPIC_CHANGED in [
        item["topic"] for item in contract["externally_produced_topics"]
    ]


@pytest.mark.integration
@pytest.mark.parametrize(
    "first_import",
    [
        "omnimarket.handlers.tenant_identity_forms",
        "omnimarket.projection.sqlite_database",
        "omnimarket.nodes.node_projection_tenant_credentials",
    ],
)
def test_node_package_export_makes_no_import_cycle(first_import: str) -> None:
    """The package exports the handler, whichever module is imported first."""
    code = (
        f"import {first_import}\n"
        "from omnimarket.nodes.node_projection_tenant_credentials import "
        "HandlerCredentialModelsChange"
    )
    done = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    assert done.returncode == 0, done.stderr


@pytest.mark.integration
@pytest.mark.asyncio
async def test_the_host_key_list_revoke_marks_only_the_named_key(
    tmp_path: Path,
) -> None:
    """OMN-28814: the revoke mark of a host's key catalogs, written on real Postgres."""
    async with _provisioned_runner() as (runner, conn, schema):
        pg = _Pg(runner, conn)
        await pg.send(TOPIC_REGISTERED, _registered(_KEY_A, ["vendor/a"]))
        await pg.send(TOPIC_REGISTERED, _registered(_KEY_B, ["vendor/b"]))
        adapter = PostgresSyncProjectionAdapter(_base_dsn(), schema=schema)
        # The handler opens only catalog files that exist; this one stands for Postgres.
        catalog_file = tmp_path / "delegation.sqlite"
        catalog_file.touch()

        marked = await asyncio.to_thread(
            HandlerHostKeyList().handle,
            ModelCredentialRevokedEvent(tenant_id=BYOK_TENANT, api_key_ref=_KEY_A),
            catalog_file,
            lambda _path: adapter,
        )

        rows = await conn.fetch(
            "SELECT api_key_ref, revoked_at IS NULL AS live "
            "FROM tenant_inference_credentials"
        )
        assert marked is True
        assert {row["api_key_ref"]: row["live"] for row in rows} == {
            _KEY_A: False,
            _KEY_B: True,
        }
