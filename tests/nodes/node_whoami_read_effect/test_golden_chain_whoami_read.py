# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""GET /v1/whoami against the app the runtime mount builds (OMN-22160, AC3 for this route).

The route answers the caller's own resolved tenant and never another's; every caller the
resolver does not know, and a resolver that is not bound at all, is refused.
"""

from __future__ import annotations

import pytest

from omnimarket.handlers.container.container_tenant_read_dependencies import (
    InMemoryHttpTenantIdentity,
)
from omnimarket.models.model_http_tenant_identity import ModelHttpTenantIdentity
from tests.nodes.tenant_read_support import (
    KEY_A,
    KEY_B,
    SLUG_A,
    SLUG_B,
    TENANT_A,
    TENANT_B,
    client_for,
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


async def test_whoami_returns_the_callers_own_tenant() -> None:
    response = await _get({"x-api-key": KEY_A})
    assert response.status_code == 200  # type: ignore[attr-defined]
    assert response.json() == {  # type: ignore[attr-defined]
        "tenant_id": str(TENANT_A),
        "tenant_slug": SLUG_A,
    }


async def test_whoami_never_returns_another_tenant() -> None:
    a = (await _get({"x-api-key": KEY_A})).json()  # type: ignore[attr-defined]
    b = (await _get({"x-api-key": KEY_B})).json()  # type: ignore[attr-defined]
    assert b == {"tenant_id": str(TENANT_B), "tenant_slug": SLUG_B}
    assert a != b
    assert str(TENANT_B) not in str(a)


async def test_whoami_ignores_a_tenant_the_request_names() -> None:
    response = await _get(
        {"x-api-key": KEY_A, "x-tenant-id": str(TENANT_B), "x-tenant-slug": SLUG_B}
    )
    assert response.json() == {  # type: ignore[attr-defined]
        "tenant_id": str(TENANT_A),
        "tenant_slug": SLUG_A,
    }


async def test_whoami_refuses_an_unknown_caller_with_401() -> None:
    response = await _get({"x-api-key": "not-a-key"})
    assert response.status_code == 401  # type: ignore[attr-defined]
    assert str(TENANT_A) not in response.text  # type: ignore[attr-defined]


async def test_whoami_refuses_a_request_with_no_credential() -> None:
    assert (await _get({})).status_code == 401  # type: ignore[attr-defined]


async def test_whoami_refuses_when_the_resolver_fails() -> None:
    class Failing:
        async def resolve(self, headers: object) -> ModelHttpTenantIdentity | None:
            raise RuntimeError("jwks unreadable")

    assert (await _get({}, Failing())).status_code == 503  # type: ignore[attr-defined]


async def test_whoami_with_the_same_tenant_control_passes() -> None:
    identity = InMemoryHttpTenantIdentity(
        {
            "k": ModelHttpTenantIdentity(
                tenant_id=TENANT_A, tenant_slug=SLUG_A, principal_id="p"
            )
        }
    )
    assert (await _get({"x-api-key": "k"}, identity)).status_code == 200  # type: ignore[attr-defined]
