# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""In-memory profile: a tenant-scoped key table that holds digests only, and two seeded tenants."""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from uuid import UUID

from omnimarket.models.model_http_tenant_identity import ModelHttpTenantIdentity
from omnimarket.nodes.node_tenant_api_keys_http.handlers.caller_identity import (
    digest_of,
)
from omnimarket.nodes.node_tenant_api_keys_http.models.model_tenant_api_keys_http import (
    EnumTenantApiKeyRevokeOutcome,
    ModelTenantApiKeyListItem,
)
from omnimarket.nodes.node_tenant_api_keys_http.protocols.protocol_tenant_api_keys_store import (
    TenantApiKeyNameConflictError,
    TenantApiKeysStoreUnavailableError,
)

TENANT_A = ModelHttpTenantIdentity(
    tenant_id=uuid.UUID("aaaaaaaa-0000-4000-8000-000000000001"),
    tenant_slug="fixture-a",
    principal_id="principal-a",
)
TENANT_B = ModelHttpTenantIdentity(
    tenant_id=uuid.UUID("bbbbbbbb-0000-4000-8000-000000000002"),
    tenant_slug="fixture-b",
    principal_id="principal-b",
)
T0 = datetime(2026, 12, 6, 1, 0, 0, tzinfo=UTC)
FIXTURE_KEY_A = "onxk_fixture-tenant-a"
FIXTURE_KEY_B = "onxk_fixture-tenant-b"
FIXTURE_SECRET = "fixture-minted-secret-0001"


class FakeKeyStore:
    """Rows keyed by id; every call is recorded so a test can read what reached the store."""

    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.calls: list[tuple[str, tuple[object, ...]]] = []
        self.rows: dict[UUID, dict[str, object]] = {}
        self.seed(TENANT_A, "a-key", FIXTURE_KEY_A)
        self.seed(TENANT_B, "b-key", FIXTURE_KEY_B)

    def seed(self, tenant: ModelHttpTenantIdentity, name: str, key: str) -> UUID:
        key_id = uuid.uuid4()
        self.rows[key_id] = {
            "tenant": tenant,
            "name": name,
            "hash": digest_of(key),
            "active": True,
            "created_at": T0,
        }
        return key_id

    def _check(self, op: str, *args: object) -> None:
        self.calls.append((op, args))
        if self.fail:
            raise TenantApiKeysStoreUnavailableError("fixture-down")

    @staticmethod
    def _item(key_id: UUID, row: Mapping[str, object]) -> ModelTenantApiKeyListItem:
        return ModelTenantApiKeyListItem(
            id=key_id,
            name=str(row["name"]),
            is_active=bool(row["active"]),
            created_at=T0,
        )

    async def resolve_by_key_hash(
        self, key_hash: str
    ) -> ModelHttpTenantIdentity | None:
        self._check("resolve", key_hash)
        for row in self.rows.values():
            if row["hash"] == key_hash and row["active"]:
                tenant = row["tenant"]
                assert isinstance(tenant, ModelHttpTenantIdentity)
                return tenant
        return None

    async def list_for_tenant(
        self, tenant_id: UUID, *, limit: int, offset: int
    ) -> Sequence[ModelTenantApiKeyListItem]:
        self._check("list", tenant_id, limit, offset)
        mine = [
            self._item(k, r)
            for k, r in self.rows.items()
            if getattr(r["tenant"], "tenant_id", None) == tenant_id
        ]
        return mine[offset : offset + limit]

    async def insert_key(
        self, *, tenant_id: UUID, name: str, key_hash: str
    ) -> ModelTenantApiKeyListItem:
        self._check("insert", tenant_id, name, key_hash)
        for row in self.rows.values():
            if (
                getattr(row["tenant"], "tenant_id", None) == tenant_id
                and row["name"] == name
                and row["active"]
            ):
                raise TenantApiKeyNameConflictError
        tenant = TENANT_A if tenant_id == TENANT_A.tenant_id else TENANT_B
        key_id = uuid.uuid4()
        self.rows[key_id] = {
            "tenant": tenant,
            "name": name,
            "hash": key_hash,
            "active": True,
            "created_at": T0,
        }
        return self._item(key_id, self.rows[key_id])

    async def revoke_key(
        self, *, tenant_id: UUID, key_id: UUID
    ) -> EnumTenantApiKeyRevokeOutcome:
        self._check("revoke", tenant_id, key_id)
        row = self.rows.get(key_id)
        if row is None or getattr(row["tenant"], "tenant_id", None) != tenant_id:
            return EnumTenantApiKeyRevokeOutcome.NOT_FOUND
        if not row["active"]:
            return EnumTenantApiKeyRevokeOutcome.ALREADY_REVOKED
        row["active"] = False
        return EnumTenantApiKeyRevokeOutcome.REVOKED

    async def close(self) -> None:
        return None
