# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""In-memory stand-ins of the three seams of POST /v1/auth/provision: claims, tenants table, Keycloak."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Mapping
from datetime import datetime
from typing import Any
from uuid import UUID

from omnimarket.nodes.node_auth_provision_effect.models.model_auth_provision import (
    ModelEffectiveDatabaseRole,
    ModelProvisionTenantRow,
)
from omnimarket.nodes.node_auth_provision_effect.protocols.protocol_keycloak_user_patcher import (
    KeycloakPatchError,
)


class FakeClaims:
    """Token ``Bearer <name>`` verifies to the claims seeded under that name; any other token is invalid."""

    def __init__(self, seeded: Mapping[str, Mapping[str, Any]]) -> None:
        self._seeded = dict(seeded)

    async def verify(self, headers: Mapping[str, str]) -> Mapping[str, Any] | None:
        scheme, _, token = headers.get("authorization", "").partition(" ")
        return self._seeded.get(token) if scheme.lower() == "bearer" else None


class FakeStore:
    """One row per ``created_by_sub``, like the partial unique index; an ``await`` between read and write widens races."""

    def __init__(self) -> None:
        self.rows: dict[str, dict[str, Any]] = {}
        self.tokens: list[dict[str, Any]] = []
        self.events: list[UUID] = []
        self._lock = asyncio.Lock()

    @staticmethod
    def _row(data: dict[str, Any]) -> ModelProvisionTenantRow:
        return ModelProvisionTenantRow(
            tenant_id=data["tenant_id"],
            tenant_slug=data["tenant_slug"],
            provisioning_state=data["state"],
            kc_patch_attempt_count=data["attempts"],
        )

    def by_id(self, tenant_id: UUID) -> dict[str, Any]:
        return next(r for r in self.rows.values() if r["tenant_id"] == tenant_id)

    async def effective_role(self) -> ModelEffectiveDatabaseRole:
        return ModelEffectiveDatabaseRole(
            role_name="fake", is_superuser=False, bypasses_rls=False
        )

    async def find_by_sub(self, sub: str) -> ModelProvisionTenantRow | None:
        await asyncio.sleep(0)
        row = self.rows.get(sub)
        return None if row is None else self._row(row)

    async def create_for_sub(
        self, *, sub: str, email: str, candidate_slug: str, fallback_slug: str
    ) -> tuple[ModelProvisionTenantRow, bool]:
        async with self._lock:
            if sub in self.rows:
                return self._row(self.rows[sub]), False
            taken = {r["tenant_slug"] for r in self.rows.values()}
            slug = fallback_slug if candidate_slug in taken else candidate_slug
            row = {
                "tenant_id": uuid.uuid4(),
                "tenant_slug": slug,
                "state": "NEEDS_KC_PATCH",
                "attempts": 0,
                "email": email,
            }
            self.rows[sub] = row
            self.events.append(row["tenant_id"])
            return self._row(row), True

    async def record_patch_result(self, *, tenant_id: UUID, error: str | None) -> None:
        row = self.by_id(tenant_id)
        row["attempts"] += 1
        if error is None:
            row["state"] = "active"

    async def mark_failed(self, *, tenant_id: UUID, reason: str) -> None:
        self.by_id(tenant_id)["state"] = "failed"

    async def store_bootstrap_token(
        self,
        *,
        token: str,
        tenant_id: UUID,
        tenant_slug: str,
        sub: str,
        expires_at: datetime,
    ) -> None:
        self.tokens.append({"token": token, "tenant_id": tenant_id, "sub": sub})


class FakePatcher:
    def __init__(self, *, failures: int = 0) -> None:
        self.failures = failures
        self.calls: list[tuple[str, UUID, str]] = []

    async def patch(self, *, sub: str, tenant_id: UUID, tenant_slug: str) -> None:
        self.calls.append((sub, tenant_id, tenant_slug))
        if self.failures > 0:
            self.failures -= 1
            raise KeycloakPatchError("attributes not visible on read-back")
