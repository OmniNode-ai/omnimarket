# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The port to the key table: SQL only, every statement scoped to one tenant, no secret in or out but the digest."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol, runtime_checkable
from uuid import UUID

from omnimarket.models.model_http_tenant_identity import ModelHttpTenantIdentity
from omnimarket.nodes.node_tenant_api_keys_http.models.model_tenant_api_keys_http import (
    EnumTenantApiKeyRevokeOutcome,
    ModelTenantApiKeyListItem,
)


class TenantApiKeysStoreUnavailableError(RuntimeError):
    """The key database could not be reached or answered with an error; the message is a class name only."""


class TenantApiKeyNameConflictError(RuntimeError):
    """The tenant already holds an active key under this name."""


class TenantApiKeyInvalidTenantError(RuntimeError):
    """The tenant does not exist."""


@runtime_checkable
class ProtocolTenantApiKeysStore(Protocol):
    async def resolve_by_key_hash(
        self, key_hash: str
    ) -> ModelHttpTenantIdentity | None:
        """The tenant of an active, unexpired key of an active tenant, else None."""
        ...

    async def list_for_tenant(
        self, tenant_id: UUID, *, limit: int, offset: int
    ) -> Sequence[ModelTenantApiKeyListItem]: ...

    async def insert_key(
        self, *, tenant_id: UUID, name: str, key_hash: str
    ) -> ModelTenantApiKeyListItem: ...

    async def revoke_key(
        self, *, tenant_id: UUID, key_id: UUID
    ) -> EnumTenantApiKeyRevokeOutcome: ...

    async def close(self) -> None: ...


__all__: list[str] = [
    "ProtocolTenantApiKeysStore",
    "TenantApiKeyInvalidTenantError",
    "TenantApiKeyNameConflictError",
    "TenantApiKeysStoreUnavailableError",
]
