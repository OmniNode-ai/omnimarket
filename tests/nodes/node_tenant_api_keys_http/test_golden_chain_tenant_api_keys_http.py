# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Create, list, revoke and cross-tenant refusal of the /v1/api-keys routes, through the mounted app.

The exemplar is tests/nodes/node_inference_credentials (same kind: tenant-gated create, list and revoke served from the
runtime mount). The key table is an in-memory fake that holds digests only, so a plaintext key reaching the store is
visible to the assertions.
"""

from __future__ import annotations

import hashlib
import importlib
import json
import logging
import re
from collections.abc import Mapping
from pathlib import Path

import httpx
import pytest
import yaml
from fastapi import FastAPI

from omnimarket.nodes.node_tenant_api_keys_http.handlers import store_postgres
from omnimarket.nodes.node_tenant_api_keys_http.handlers.caller_identity import (
    TenantKeyOrBearerIdentity,
)
from omnimarket.nodes.node_tenant_api_keys_http.handlers.handler_tenant_api_keys import (
    HandlerTenantApiKeys,
)
from omnimarket.nodes.node_tenant_api_keys_http.handlers.http_app import create_app
from omnimarket.nodes.node_tenant_api_keys_http.handlers.http_dependencies import (
    load_settings,
)
from tests.nodes.node_tenant_api_keys_http.fakes import (
    FIXTURE_KEY_A,
    FIXTURE_KEY_B,
    TENANT_A,
    TENANT_B,
    FakeKeyStore,
)

pytestmark = pytest.mark.unit
CONTRACT = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_tenant_api_keys_http/contract.yaml"
)
PREFIX = "/v1/api-keys"
AUTH_A = {"x-api-key": FIXTURE_KEY_A}
AUTH_B = {"x-api-key": FIXTURE_KEY_B}
SECRET_FIELDS = {"key_hash", "hash", "key", "plaintext_key"}


def _app(store: FakeKeyStore) -> FastAPI:
    settings = load_settings()
    return create_app(
        store=store,
        identity=TenantKeyOrBearerIdentity(
            store=store,
            header=settings.header,
            prefix=settings.prefix,
            bearer=_NoBearer(),
        ),
    )


class _NoBearer:
    async def resolve(self, headers: Mapping[str, str]) -> None:
        return None


def _client(store: FakeKeyStore) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=_app(store)), base_url="http://runtime"
    )


def test_contract_declares_an_on_demand_trigger_for_the_http_mount() -> None:
    dispatch = yaml.safe_load(CONTRACT.read_text())["runtime_dispatch"]
    assert dispatch["external_trigger"] is True
    assert PREFIX in dispatch["on_demand"]["command"]
    assert dispatch["on_demand"]["owner"]


def test_test_module_carries_no_suppression_comment() -> None:
    source = Path(__file__).read_text()
    assert "type: " + "ignore" not in source
    assert "no" + "qa" not in source


def test_contract_declares_the_mount_the_routes_and_a_resolvable_handler() -> None:
    contract = yaml.safe_load(CONTRACT.read_text())
    handler = contract["handler"]
    assert getattr(importlib.import_module(handler["module"]), handler["name"]) is (
        HandlerTenantApiKeys
    )
    factory_module, _, factory = contract["http_mount"]["factory"].partition(":")
    assert getattr(importlib.import_module(factory_module), factory) is create_app
    assert contract["http_mount"]["path_prefix"] == PREFIX
    assert {(r["method"], r["path"]) for r in contract["http_routes"]} == {
        ("POST", PREFIX),
        ("GET", PREFIX),
        ("DELETE", f"{PREFIX}/{{key_id}}"),
    }
    assert {r["authorization"] for r in contract["http_routes"]} == {"tenant"}


async def test_create_returns_the_key_once_and_stores_the_digest_only(
    caplog: pytest.LogCaptureFixture,
) -> None:
    store = FakeKeyStore()
    caplog.set_level(logging.DEBUG)
    async with _client(store) as client:
        created = await client.post(PREFIX, headers=AUTH_A, json={"name": "ci"})
        assert created.status_code == 201
        body = created.json()
        plaintext = body["plaintext_key"]
        assert plaintext.startswith("onxk_")
        listed = await client.get(PREFIX, headers=AUTH_A)
    insert = next(args for op, args in store.calls if op == "insert")
    assert insert[2] == hashlib.sha256(plaintext.encode()).hexdigest()
    assert plaintext not in repr(store.calls)
    assert plaintext not in caplog.text
    assert plaintext not in listed.text
    assert any(row["id"] == body["id"] for row in listed.json())


async def test_a_created_key_authenticates_the_next_request() -> None:
    store = FakeKeyStore()
    async with _client(store) as client:
        plaintext = (
            await client.post(PREFIX, headers=AUTH_A, json={"name": "next"})
        ).json()["plaintext_key"]
        again = await client.get(PREFIX, headers={"x-api-key": plaintext})
    assert again.status_code == 200


async def test_create_refuses_a_name_an_active_key_holds_and_a_bad_body() -> None:
    store = FakeKeyStore()
    async with _client(store) as client:
        taken = await client.post(PREFIX, headers=AUTH_A, json={"name": "a-key"})
        empty = await client.post(PREFIX, headers=AUTH_A, json={"name": "  "})
        notjson = await client.post(PREFIX, headers=AUTH_A, content=b"{")
        missing = await client.post(PREFIX, headers=AUTH_A, json={})
    assert taken.status_code == 409
    assert "plaintext_key" not in taken.text
    assert (empty.status_code, notjson.status_code, missing.status_code) == (
        422,
        400,
        422,
    )


async def test_list_returns_the_callers_own_keys_with_no_secret_material() -> None:
    store = FakeKeyStore()
    async with _client(store) as client:
        answer = await client.get(PREFIX, headers=AUTH_A)
    rows = answer.json()
    assert answer.status_code == 200
    assert [r["name"] for r in rows] == ["a-key"]
    assert set(rows[0]) == {"id", "name", "is_active", "created_at", "last_used_at"}
    assert not SECRET_FIELDS & set(rows[0])
    assert FIXTURE_KEY_A not in answer.text
    assert hashlib.sha256(FIXTURE_KEY_A.encode()).hexdigest() not in answer.text
    assert "b-key" not in answer.text


async def test_list_refuses_an_out_of_range_page() -> None:
    async with _client(FakeKeyStore()) as client:
        too_big = await client.get(f"{PREFIX}?limit=100000", headers=AUTH_A)
        negative = await client.get(f"{PREFIX}?offset=-1", headers=AUTH_A)
        junk = await client.get(f"{PREFIX}?limit=x", headers=AUTH_A)
    assert (too_big.status_code, negative.status_code, junk.status_code) == (
        422,
        422,
        422,
    )


async def test_revoke_is_idempotent_and_the_revoked_key_stops_authenticating() -> None:
    store = FakeKeyStore()
    async with _client(store) as client:
        key_id = (await client.get(PREFIX, headers=AUTH_A)).json()[0]["id"]
        foreign = await client.delete(f"{PREFIX}/{key_id}", headers=AUTH_B)
        mine = await client.delete(f"{PREFIX}/{key_id}", headers=AUTH_A)
        # the only key tenant A held authenticated that call; it is revoked now
        after = await client.get(PREFIX, headers=AUTH_A)
    assert foreign.status_code == 404
    assert (mine.status_code, mine.json()) == (
        200,
        {"ok": True, "already_revoked": False},
    )
    assert after.status_code == 401


async def test_a_second_revoke_answers_already_revoked() -> None:
    store = FakeKeyStore()
    keeper = store.seed(TENANT_A, "keeper", "onxk_keeper")
    other = store.seed(TENANT_A, "other", "onxk_other")
    async with _client(store) as client:
        one = await client.delete(
            f"{PREFIX}/{other}", headers={"x-api-key": "onxk_keeper"}
        )
        two = await client.delete(
            f"{PREFIX}/{other}", headers={"x-api-key": "onxk_keeper"}
        )
    assert one.json() == {"ok": True, "already_revoked": False}
    assert two.json() == {"ok": True, "already_revoked": True}
    assert store.rows[keeper]["active"] is True


async def test_cross_tenant_revoke_is_404_and_changes_no_row() -> None:
    store = FakeKeyStore()
    b_id = next(k for k, r in store.rows.items() if r["tenant"] == TENANT_B)
    before = dict(store.rows[b_id])
    async with _client(store) as client:
        answer = await client.delete(f"{PREFIX}/{b_id}", headers=AUTH_A)
        listed = await client.get(PREFIX, headers=AUTH_A)
    assert answer.status_code == 404
    assert store.rows[b_id] == before
    assert str(b_id) not in listed.text


async def test_revoke_of_a_malformed_id_is_422() -> None:
    async with _client(FakeKeyStore()) as client:
        answer = await client.delete(f"{PREFIX}/not-a-uuid", headers=AUTH_A)
    assert answer.status_code == 422


async def test_no_credential_is_401_and_nothing_is_read_or_written() -> None:
    store = FakeKeyStore()
    async with _client(store) as client:
        absent = await client.get(PREFIX)
        wrong = await client.post(
            PREFIX, headers={"x-api-key": "onxk_nope"}, json={"name": "x"}
        )
        unresolved_bearer = await client.get(
            PREFIX, headers={"authorization": "Bearer x"}
        )
    assert absent.status_code == 401
    assert absent.json()["code"] == "auth.credential.absent"
    assert wrong.status_code == 401
    assert wrong.json()["code"] == "auth.credential.invalid"
    assert unresolved_bearer.status_code == 401
    assert [op for op, _ in store.calls] == ["resolve"]


async def test_a_down_key_store_is_503_never_a_success() -> None:
    async with _client(FakeKeyStore(fail=True)) as client:
        answer = await client.get(PREFIX, headers=AUTH_A)
    assert answer.status_code == 503
    assert json.loads(answer.text)["detail"]


def test_store_sql_selects_the_digest_nowhere_but_the_resolver_and_filters_by_tenant() -> (
    None
):
    reads = [store_postgres._SQL_LIST, store_postgres._SQL_INSERT]
    assert all(
        "key_hash" not in re.sub(r"\(.*?\)", "", s.split("RETURNING")[-1])
        for s in reads
    )
    assert "tenant_id = $1" in store_postgres._SQL_LIST
    assert "tenant_id = $2" in store_postgres._SQL_REVOKE
    assert "expires_at" in store_postgres._SQL_RESOLVE
    assert "provisioning_state = 'active'" in store_postgres._SQL_RESOLVE
