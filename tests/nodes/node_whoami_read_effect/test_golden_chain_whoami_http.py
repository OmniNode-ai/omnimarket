# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""GET /v1/whoami against the app the runtime mount builds (port of the onex-api route)."""

from __future__ import annotations

import pytest

from omnimarket.models.model_http_tenant_identity import ModelHttpTenantIdentity
from tests.nodes.tenant_read_support import (
    KEY_A,
    KEY_B,
    SLUG_A,
    SLUG_B,
    TENANT_A,
    TENANT_B,
    client_for,
    contract_of,
    mounted_factory,
    seeded_identity,
)

pytestmark = pytest.mark.unit
NODE = "node_whoami_read_effect"
PATH = "/v1/whoami"


async def _get(headers: dict[str, str], identity: object | None = None) -> object:
    app = mounted_factory(NODE)(identity=identity or seeded_identity())
    async with client_for(app) as client:
        return await client.get(PATH, headers=headers)


async def test_returns_the_callers_own_tenant() -> None:
    response = await _get({"x-api-key": KEY_A})  # type: ignore[assignment]
    assert response.status_code == 200  # type: ignore[attr-defined]
    assert response.json() == {  # type: ignore[attr-defined]
        "tenant_id": str(TENANT_A),
        "tenant_slug": SLUG_A,
    }


async def test_never_returns_another_tenant() -> None:
    a = await _get({"x-api-key": KEY_A})
    b = await _get({"x-api-key": KEY_B})
    assert a.json()["tenant_id"] == str(TENANT_A)  # type: ignore[attr-defined]
    assert b.json() == {"tenant_id": str(TENANT_B), "tenant_slug": SLUG_B}  # type: ignore[attr-defined]
    assert str(TENANT_B) not in a.text  # type: ignore[attr-defined]


async def test_a_query_or_header_cannot_name_another_tenant() -> None:
    app = mounted_factory(NODE)(identity=seeded_identity())
    async with client_for(app) as client:
        response = await client.get(
            PATH,
            params={"tenant_id": str(TENANT_B)},
            headers={"x-api-key": KEY_A, "x-tenant-id": str(TENANT_B)},
        )
    assert response.json()["tenant_id"] == str(TENANT_A)


async def test_unauthenticated_is_refused() -> None:
    response = await _get({})
    assert response.status_code == 401  # type: ignore[attr-defined]


async def test_unbound_identity_refuses_every_request() -> None:
    class _Unbound:
        async def resolve(self, headers: object) -> ModelHttpTenantIdentity | None:
            raise RuntimeError("no overlay")

    response = await _get({"x-api-key": KEY_A}, identity=_Unbound())
    assert response.status_code == 503  # type: ignore[attr-defined]


def test_contract_mounts_exactly_the_route() -> None:
    contract = contract_of(NODE)
    assert contract["http_mount"]["path_prefix"] == PATH
    assert contract["http_route"]["path"] == PATH
    assert contract["http_route"]["methods"] == ["GET"]
