# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""POST /v1/auth/provision: first sign-in creates the tenant; a retry yields the same one."""

from __future__ import annotations

import pytest

from omnimarket.models.model_bearer_subject import ModelBearerSubject
from omnimarket.nodes.node_auth_provision_effect.handlers.in_memory_store import (
    InMemoryProvisionStore,
)
from tests.nodes.tenant_read_support import client_for, contract_of, mounted_factory

pytestmark = pytest.mark.unit
NODE = "node_auth_provision_effect"
PATH = "/v1/auth/provision"


class _Subjects:
    def __init__(self, seeded: dict[str, ModelBearerSubject]) -> None:
        self._seeded = seeded

    async def resolve(self, headers: dict[str, str]) -> ModelBearerSubject | None:
        return self._seeded.get(headers.get("authorization", ""))


SUB_A = ModelBearerSubject(sub="kc-sub-a", email="alice@example.com")
SUB_B = ModelBearerSubject(sub="kc-sub-b", email="alice@example.org")
SUBJECTS = {"Bearer a": SUB_A, "Bearer b": SUB_B}


def _app(store: InMemoryProvisionStore) -> object:
    return mounted_factory(NODE)(subjects=_Subjects(SUBJECTS), store=store)


async def _post(app: object, token: str | None) -> object:
    headers = {"authorization": token} if token else {}
    async with client_for(app) as client:  # type: ignore[arg-type]
        return await client.post(PATH, headers=headers)


async def test_first_sign_in_creates_the_tenant() -> None:
    store = InMemoryProvisionStore()
    response = await _post(_app(store), "Bearer a")
    assert response.status_code == 200  # type: ignore[attr-defined]
    body = response.json()  # type: ignore[attr-defined]
    assert body["tenant_slug"] == "alice"
    assert len(store.tenants) == 1


async def test_lost_response_retry_yields_exactly_one_tenant() -> None:
    store = InMemoryProvisionStore()
    app = _app(store)
    first = await _post(app, "Bearer a")
    retry = await _post(app, "Bearer a")  # the client never saw the first answer
    assert first.json() == retry.json()  # type: ignore[attr-defined]
    assert len(store.tenants) == 1


async def test_concurrent_retries_yield_exactly_one_tenant() -> None:
    import asyncio

    store = InMemoryProvisionStore()
    app = _app(store)
    results = await asyncio.gather(*[_post(app, "Bearer a") for _ in range(5)])
    assert {r.json()["tenant_id"] for r in results} == {  # type: ignore[attr-defined]
        results[0].json()["tenant_id"]  # type: ignore[attr-defined]
    }
    assert len(store.tenants) == 1


async def test_two_users_with_one_email_prefix_get_distinct_tenants() -> None:
    store = InMemoryProvisionStore()
    app = _app(store)
    a = (await _post(app, "Bearer a")).json()  # type: ignore[attr-defined]
    b = (await _post(app, "Bearer b")).json()  # type: ignore[attr-defined]
    assert a["tenant_id"] != b["tenant_id"]
    assert a["tenant_slug"] != b["tenant_slug"]
    assert len(store.tenants) == 2


async def test_unauthenticated_is_refused_and_creates_nothing() -> None:
    store = InMemoryProvisionStore()
    response = await _post(_app(store), None)
    assert response.status_code == 401  # type: ignore[attr-defined]
    assert store.tenants == {}


async def test_unbound_resolver_refuses() -> None:
    store = InMemoryProvisionStore()
    app = mounted_factory(NODE)(subjects=None, store=store)
    # no overlay in the test environment: the resolver cannot be built
    response = await _post(app, "Bearer a")
    assert response.status_code == 503  # type: ignore[attr-defined]
    assert store.tenants == {}


def test_contract_mounts_exactly_the_route() -> None:
    contract = contract_of(NODE)
    assert contract["http_mount"]["path_prefix"] == PATH
    assert contract["http_route"]["path"] == PATH
    assert contract["http_route"]["methods"] == ["POST"]
