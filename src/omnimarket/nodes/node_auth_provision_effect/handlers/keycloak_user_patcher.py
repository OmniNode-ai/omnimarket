# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Writes ``tenant_id``, ``tenant_slug`` and ``principal_id`` onto a Keycloak user through the admin REST API.

Ported from the onex-api provision route. The user update is a full-representation replace, so the writable identity
fields are echoed forward (a missing field would be deleted); a 200 or 204 is not proof, so the user is read back on a
short schedule and only visible attributes count as success.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any
from uuid import UUID

import httpx

from omnimarket.nodes.node_auth_provision_effect.protocols.protocol_keycloak_user_patcher import (
    KeycloakPatchError,
)

logger = logging.getLogger(__name__)

PRINCIPAL_ID_PREFIX = "t-"
VERIFY_DELAYS_SECONDS: tuple[float, ...] = (0.0, 0.25, 0.75, 2.0)
_PRESERVED_IDENTITY_FIELDS = (
    "username",
    "email",
    "firstName",
    "lastName",
    "emailVerified",
    "enabled",
    "requiredActions",
)


def derive_principal_id(tenant_id: UUID) -> str:
    """The immutable principal of a tenant: ``t-`` and the 32 hex characters of its id."""
    return f"{PRINCIPAL_ID_PREFIX}{tenant_id.hex}"


class KeycloakAdminUserPatcher:
    def __init__(
        self,
        *,
        admin_base_url: str,
        realm: str,
        client_id: str,
        client_secret: str,
        timeout_seconds: float = 10.0,
        verify_delays: tuple[float, ...] = VERIFY_DELAYS_SECONDS,
    ) -> None:
        self._base = admin_base_url.rstrip("/")
        self._realm = realm
        self._client_id = client_id
        self._client_secret = client_secret
        self._timeout = timeout_seconds
        self._delays = verify_delays

    async def patch(self, *, sub: str, tenant_id: UUID, tenant_slug: str) -> None:
        expected = {
            "tenant_id": [str(tenant_id)],
            "tenant_slug": [tenant_slug],
            "principal_id": [derive_principal_id(tenant_id)],
        }
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            token = await client.post(
                f"{self._base}/realms/{self._realm}/protocol/openid-connect/token",
                data={
                    "grant_type": "client_credentials",
                    "client_id": self._client_id,
                    "client_secret": self._client_secret,
                },
            )
            if token.status_code != 200:
                raise KeycloakPatchError(
                    f"admin token fetch failed: {token.status_code}"
                )
            auth = {"Authorization": f"Bearer {token.json()['access_token']}"}
            url = f"{self._base}/admin/realms/{self._realm}/users/{sub}"
            found = await client.get(url, headers=auth)
            if found.status_code == 404:
                raise KeycloakPatchError("user not found for sub")
            if found.status_code != 200:
                raise KeycloakPatchError(f"user lookup failed: {found.status_code}")
            user: dict[str, Any] = found.json()
            body: dict[str, Any] = {
                field: user[field]
                for field in _PRESERVED_IDENTITY_FIELDS
                if user.get(field) is not None
            }
            body["attributes"] = {**(user.get("attributes") or {}), **expected}
            put = await client.put(url, headers=auth, json=body)
            if put.status_code not in (200, 204):
                raise KeycloakPatchError(f"attribute patch failed: {put.status_code}")
            for delay in self._delays:
                if delay:
                    await asyncio.sleep(delay)
                check = await client.get(url, headers=auth)
                if check.status_code != 200:
                    continue
                seen = check.json().get("attributes") or {}
                if all(seen.get(key) == value for key, value in expected.items()):
                    return
        raise KeycloakPatchError(
            f"attributes not visible on read-back after {len(self._delays)} attempts"
        )
