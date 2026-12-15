# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""POST /v1/auth/provision against the app the runtime mount builds (OMN-22160, AC2 and AC3 for this route).

The first sign-in of a Keycloak user creates one tenant; a second sign-in, a retried one whose first response was lost,
and two concurrent ones return that same tenant. A caller never receives another user's tenant.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from omnimarket.nodes.node_auth_provision_effect.handlers.handler_auth_provision import (
    KC_PATCH_MAX_ATTEMPTS,
)
from omnimarket.nodes.node_auth_provision_effect.handlers.http_app import UNBOUND_DETAIL
from tests.nodes.node_auth_provision_effect.fakes import (
    FakeClaims,
    FakePatcher,
    FakeStore,
)
from tests.nodes.tenant_read_support import client_for, mounted_factory

pytestmark = pytest.mark.unit
NODE = "node_auth_provision_effect"
PATH = "/v1/auth/provision"
ALICE = {"sub": "kc-alice", "email": "alice.smith@example.invalid"}
BOB = {"sub": "kc-bob", "email": "bob@example.invalid"}
CLAIMS = {
    "alice": ALICE,
    "alice2": {"sub": "kc-alice-2", "email": "alice.smith@other.invalid"},
    "bob": BOB,
    "nomail": {"sub": "kc-nomail"},
}


def _app(store: FakeStore, patcher: FakePatcher | None = None) -> Any:
    return mounted_factory(NODE)(
        verifier=FakeClaims(CLAIMS), store=store, patcher=patcher or FakePatcher()
    )


async def _post(app: Any, who: str | None = "alice") -> Any:
    headers = {} if who is None else {"authorization": f"Bearer {who}"}
    async with client_for(app) as client:
        return await client.post(PATH, headers=headers)


async def test_first_sign_in_creates_one_active_tenant_with_a_bootstrap_token() -> None:
    store, patcher = FakeStore(), FakePatcher()
    response = await _post(_app(store, patcher))
    assert response.status_code == 200
    body = response.json()
    assert set(body) == {
        "tenant_id",
        "tenant_slug",
        "bootstrap_token",
        "bootstrap_token_expires_at",
    }
    assert body["tenant_slug"] == "alice-smith"
    assert len(store.rows) == 1
    row = store.rows["kc-alice"]
    assert row["state"] == "active"
    assert str(row["tenant_id"]) == body["tenant_id"]
    assert patcher.calls == [("kc-alice", row["tenant_id"], "alice-smith")]
    assert len(store.events) == 1


async def test_a_second_sign_in_returns_the_same_tenant_and_creates_none() -> None:
    store, patcher = FakeStore(), FakePatcher()
    app = _app(store, patcher)
    first = (await _post(app)).json()
    second = (await _post(app)).json()
    assert (second["tenant_id"], second["tenant_slug"]) == (
        first["tenant_id"],
        first["tenant_slug"],
    )
    assert second["bootstrap_token"] != first["bootstrap_token"]
    assert len(store.rows) == 1
    assert len(store.events) == 1
    assert len(patcher.calls) == 1


async def test_a_signup_whose_response_is_lost_and_retried_yields_one_tenant() -> None:
    store = FakeStore()
    app = _app(store)
    await _post(app)  # the response of this call never reaches the caller
    retried = await _post(app)
    assert retried.status_code == 200
    assert len(store.rows) == 1
    assert retried.json()["tenant_id"] == str(store.rows["kc-alice"]["tenant_id"])


async def test_concurrent_sign_ins_of_one_user_yield_one_tenant() -> None:
    store = FakeStore()
    app = _app(store)
    responses = await asyncio.gather(*(_post(app) for _ in range(5)))
    assert {r.status_code for r in responses} == {200}
    assert len(store.rows) == 1
    assert len({r.json()["tenant_id"] for r in responses}) == 1


async def test_one_user_never_receives_anothers_tenant() -> None:
    store = FakeStore()
    app = _app(store)
    alice = (await _post(app, "alice")).json()
    bob = (await _post(app, "bob")).json()
    assert len(store.rows) == 2
    assert alice["tenant_id"] != bob["tenant_id"]
    again = (await _post(app, "alice")).json()
    assert again["tenant_id"] == alice["tenant_id"] != bob["tenant_id"]
    assert {t["sub"]: t["tenant_id"] for t in store.tokens}["kc-bob"] == store.rows[
        "kc-bob"
    ]["tenant_id"]


async def test_a_failed_keycloak_patch_keeps_the_tenant_and_the_next_call_heals_it() -> (
    None
):
    store, patcher = FakeStore(), FakePatcher(failures=1)
    app = _app(store, patcher)
    first = await _post(app)
    assert first.status_code == 200
    assert store.rows["kc-alice"]["state"] == "NEEDS_KC_PATCH"
    second = await _post(app)
    assert second.status_code == 200
    assert second.json()["tenant_id"] == first.json()["tenant_id"]
    assert store.rows["kc-alice"]["state"] == "active"
    assert len(store.rows) == 1


async def test_a_retry_that_fails_to_patch_answers_503_and_issues_no_token() -> None:
    store, patcher = FakeStore(), FakePatcher(failures=2)
    app = _app(store, patcher)
    await _post(app)
    issued = len(store.tokens)
    response = await _post(app)
    assert response.status_code == 503
    assert len(store.tokens) == issued


async def test_the_tenant_fails_after_the_maximum_patch_attempts() -> None:
    store, patcher = FakeStore(), FakePatcher(failures=1000)
    app = _app(store, patcher)
    await _post(app)
    for _ in range(KC_PATCH_MAX_ATTEMPTS):
        assert (await _post(app)).status_code == 503
    assert (await _post(app)).status_code == 503
    assert store.rows["kc-alice"]["state"] == "failed"
    assert (await _post(app)).status_code == 503
    assert len(store.rows) == 1


async def test_a_collision_on_the_slug_takes_the_suffix_variant() -> None:
    store = FakeStore()
    app = _app(store)
    first = (await _post(app, "alice")).json()
    second = (await _post(app, "alice2")).json()
    assert first["tenant_slug"] == "alice-smith"
    assert second["tenant_slug"].startswith("alice-smith-")
    assert len(store.rows) == 2


async def test_a_token_with_no_email_cannot_create_a_tenant() -> None:
    store = FakeStore()
    response = await _post(_app(store), "nomail")
    assert response.status_code == 400
    assert store.rows == {}


@pytest.mark.parametrize("who", [None, "mallory"])
async def test_a_missing_or_invalid_token_is_refused_and_creates_nothing(
    who: str | None,
) -> None:
    store = FakeStore()
    response = await _post(_app(store), who)
    assert response.status_code == 401
    assert store.rows == {}
    assert store.tokens == []


async def test_with_no_overlay_and_no_binding_every_request_is_refused() -> None:
    app = mounted_factory(NODE)()
    response = await _post(app)
    assert response.status_code == 503
    assert response.json() == {"detail": UNBOUND_DETAIL}
