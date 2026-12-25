# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The key-table port on asyncpg: one lazy pool, the DSN read from the environment variable the contract names.

Every statement filters by tenant and none selects the digest column, except the resolver that compares it. A driver
error becomes a typed error carrying the class name only, never a DSN, a statement or a driver message.
"""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Mapping, Sequence
from typing import Any
from uuid import UUID

import asyncpg

from omnimarket.models.model_http_tenant_identity import ModelHttpTenantIdentity
from omnimarket.nodes.node_tenant_api_keys_http.models.model_tenant_api_keys_http import (
    EnumTenantApiKeyRevokeOutcome,
    ModelTenantApiKeyListItem,
)
from omnimarket.nodes.node_tenant_api_keys_http.protocols.protocol_tenant_api_keys_store import (
    TenantApiKeyInvalidTenantError,
    TenantApiKeyNameConflictError,
    TenantApiKeysStoreUnavailableError,
)

logger = logging.getLogger(__name__)

# The partial unique index on (tenant_id, name) WHERE is_active; the other unique index is on the digest.
NAME_ACTIVE_UNIQUE_INDEX = "uq_tenant_api_keys_tenant_id_name_active"
TENANT_FOREIGN_KEY = "tenant_api_keys_tenant_id_fkey"

_SQL_RESOLVE = (
    "SELECT t.tenant_id, t.tenant_slug, k.id "
    "FROM tenant_api_keys k JOIN tenants t ON t.tenant_id = k.tenant_id "
    "WHERE k.key_hash = $1 AND k.is_active = true AND k.revoked_at IS NULL "
    "AND (k.expires_at IS NULL OR k.expires_at > now()) "
    "AND t.provisioning_state = 'active'"
)
_SQL_TOUCH = "UPDATE tenant_api_keys SET last_used_at = now() WHERE id = $1"
_SQL_LIST = (
    "SELECT id, name, is_active, created_at, last_used_at FROM tenant_api_keys "
    "WHERE tenant_id = $1 ORDER BY created_at DESC LIMIT $2 OFFSET $3"
)
_SQL_INSERT = (
    "INSERT INTO tenant_api_keys (tenant_id, name, key_hash) VALUES ($1, $2, $3) "
    "RETURNING id, name, is_active, created_at, last_used_at"
)
# One statement: "does the key exist for this tenant" and "did this call revoke it" read one snapshot.
_SQL_REVOKE = (
    "WITH target AS (SELECT id, is_active FROM tenant_api_keys WHERE id = $1 AND tenant_id = $2 FOR UPDATE), "
    "revoked AS (UPDATE tenant_api_keys k SET is_active = false, revoked_at = now() FROM target "
    "WHERE k.id = target.id AND target.is_active RETURNING k.id) "
    "SELECT (SELECT count(*) FROM target), (SELECT count(*) FROM revoked)"
)

_POOL_MAX_SIZE = 4
_QUERY_TIMEOUT_SECONDS = 15.0


def _unavailable(exc: BaseException) -> TenantApiKeysStoreUnavailableError:
    return TenantApiKeysStoreUnavailableError(type(exc).__name__)


def _item(row: Any) -> ModelTenantApiKeyListItem:
    return ModelTenantApiKeyListItem(
        id=row[0],
        name=row[1],
        is_active=row[2],
        created_at=row[3],
        last_used_at=row[4],
    )


class PostgresTenantApiKeysStore:
    def __init__(
        self, *, dsn_env: str, environ: Mapping[str, str] | None = None
    ) -> None:
        self._dsn_env = dsn_env
        self._environ = environ if environ is not None else os.environ
        self._pool: asyncpg.Pool | None = None
        self._lock = asyncio.Lock()

    async def _get_pool(self) -> asyncpg.Pool:
        async with self._lock:
            if self._pool is None:
                dsn = self._environ.get(self._dsn_env, "")
                if not dsn:
                    raise TenantApiKeysStoreUnavailableError("DatabaseUrlNotSet")
                self._pool = await asyncpg.create_pool(
                    dsn=dsn,
                    min_size=1,
                    max_size=_POOL_MAX_SIZE,
                    command_timeout=_QUERY_TIMEOUT_SECONDS,
                )
            return self._pool

    async def resolve_by_key_hash(
        self, key_hash: str
    ) -> ModelHttpTenantIdentity | None:
        try:
            pool = await self._get_pool()
            row = await pool.fetchrow(_SQL_RESOLVE, key_hash)
            if row is None or not row[1]:
                return None
            try:
                await pool.execute(_SQL_TOUCH, row[2])
            except (
                Exception
            ) as exc:  # best effort: a tracking failure never blocks authentication
                logger.warning("last_used_at update failed (%s)", type(exc).__name__)
            return ModelHttpTenantIdentity(
                tenant_id=row[0], tenant_slug=row[1], principal_id=str(row[2])
            )
        except TenantApiKeysStoreUnavailableError:
            raise
        except Exception as exc:
            raise _unavailable(exc) from None

    async def list_for_tenant(
        self, tenant_id: UUID, *, limit: int, offset: int
    ) -> Sequence[ModelTenantApiKeyListItem]:
        try:
            pool = await self._get_pool()
            rows = await pool.fetch(_SQL_LIST, tenant_id, limit, offset)
        except TenantApiKeysStoreUnavailableError:
            raise
        except Exception as exc:
            raise _unavailable(exc) from None
        return [_item(r) for r in rows]

    async def insert_key(
        self, *, tenant_id: UUID, name: str, key_hash: str
    ) -> ModelTenantApiKeyListItem:
        try:
            pool = await self._get_pool()
            row = await pool.fetchrow(_SQL_INSERT, tenant_id, name, key_hash)
        except TenantApiKeysStoreUnavailableError:
            raise
        except asyncpg.UniqueViolationError as exc:
            if getattr(exc, "constraint_name", None) == NAME_ACTIVE_UNIQUE_INDEX:
                raise TenantApiKeyNameConflictError from None
            raise _unavailable(exc) from None
        except asyncpg.ForeignKeyViolationError as exc:
            if getattr(exc, "constraint_name", None) == TENANT_FOREIGN_KEY:
                raise TenantApiKeyInvalidTenantError from None
            raise _unavailable(exc) from None
        except Exception as exc:
            raise _unavailable(exc) from None
        if row is None:
            raise TenantApiKeysStoreUnavailableError("EmptyInsertReturning")
        return _item(row)

    async def revoke_key(
        self, *, tenant_id: UUID, key_id: UUID
    ) -> EnumTenantApiKeyRevokeOutcome:
        try:
            pool = await self._get_pool()
            row = await pool.fetchrow(_SQL_REVOKE, key_id, tenant_id)
        except TenantApiKeysStoreUnavailableError:
            raise
        except Exception as exc:
            raise _unavailable(exc) from None
        if row is None:
            raise TenantApiKeysStoreUnavailableError("EmptyRevokeDecision")
        matched, transitioned = int(row[0]), int(row[1])
        if transitioned > 0:
            return EnumTenantApiKeyRevokeOutcome.REVOKED
        if matched > 0:
            return EnumTenantApiKeyRevokeOutcome.ALREADY_REVOKED
        return EnumTenantApiKeyRevokeOutcome.NOT_FOUND

    async def close(self) -> None:
        async with self._lock:
            if self._pool is not None:
                await self._pool.close()
                self._pool = None


__all__: list[str] = ["PostgresTenantApiKeysStore"]
