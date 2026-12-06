# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ``tenants`` table (the same table the onex-api provision route wrote) behind ``ProtocolAuthProvisionStore``.

Idempotency by ``sub`` rests on the partial unique index ``uniq_tenants_created_by_sub``: the insert is
``ON CONFLICT DO NOTHING`` and a conflict returns the row already there, so a retried signup finds one tenant, never two.
A driver failure is raised as ``AuthProvisionStoreUnavailableError`` carrying the class name only.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any
from uuid import UUID

import asyncpg

from omnimarket.nodes.node_auth_provision_effect.models.model_auth_provision import (
    ModelEffectiveDatabaseRole,
    ModelProvisionTenantRow,
)

TENANT_CREATED = "TENANT_CREATED"
TENANT_EVENTS_TOPIC = "onex.tenant.events"  # onex-topic-allow: control-plane tenant lifecycle topic the outbox flush writes

_COLUMNS = "tenant_id, tenant_slug, provisioning_state, kc_patch_attempt_count"
_BY_SUB = f"SELECT {_COLUMNS} FROM tenants WHERE created_by_sub = $1 LIMIT 1"
_SLUG_TAKEN = "SELECT 1 FROM tenants WHERE tenant_slug = $1 LIMIT 1"
_LOCK = "SELECT pg_advisory_xact_lock(hashtextextended($1, 0))"
_INSERT = f"""
INSERT INTO tenants (tenant_slug, slug, name, owner_email, created_by_sub, provisioning_state)
VALUES ($1, $1, $1, $2, $3, 'NEEDS_KC_PATCH')
ON CONFLICT (created_by_sub) WHERE created_by_sub IS NOT NULL DO NOTHING
RETURNING {_COLUMNS}, name, created_at
"""
_EFFECTIVE_ROLE = """
SELECT rolname AS role_name, rolsuper AS is_superuser, rolbypassrls AS bypasses_rls
FROM pg_roles WHERE rolname = current_user
"""
_DEFAULT_PLAN = "SELECT code FROM plan_tiers WHERE is_default ORDER BY code LIMIT 1"
_INSERT_PLAN = """
INSERT INTO tenant_plans (tenant_id, plan_code) VALUES ($1, $2)
ON CONFLICT (tenant_id) WHERE is_active = true DO NOTHING
"""
_INSERT_OUTBOX = (
    "INSERT INTO tenant_event_outbox (topic, envelope) VALUES ($1, $2::jsonb)"
)
_PATCH_OK = """
UPDATE tenants SET provisioning_state = 'active', kc_patch_attempt_count = kc_patch_attempt_count + 1,
       kc_patch_last_error = NULL
WHERE tenant_id = $1 AND provisioning_state IN ('NEEDS_KC_PATCH', 'active')
"""
_PATCH_FAILED = """
UPDATE tenants SET kc_patch_attempt_count = kc_patch_attempt_count + 1, kc_patch_last_error = $2
WHERE tenant_id = $1 AND provisioning_state = 'NEEDS_KC_PATCH'
"""
_MARK_FAILED = "UPDATE tenants SET provisioning_state = 'failed', kc_patch_last_error = $2 WHERE tenant_id = $1"
_STORE_TOKEN = """
INSERT INTO bootstrap_tokens (token_hash, tenant_id, tenant_slug, sub, expires_at)
VALUES (digest($1, 'sha256'), $2, $3, $4, $5)
"""


class AuthProvisionStoreUnavailableError(Exception):
    """The identity database could not be reached or refused the statement; the class name only."""


def _row(record: Any) -> ModelProvisionTenantRow:
    return ModelProvisionTenantRow(
        tenant_id=record["tenant_id"],
        tenant_slug=record["tenant_slug"],
        provisioning_state=record["provisioning_state"],
        kc_patch_attempt_count=record["kc_patch_attempt_count"],
    )


def tenant_created_envelope(
    *,
    correlation_id: UUID,
    tenant_id: UUID,
    tenant_slug: str,
    name: str | None,
    status: str,
    created_at: datetime,
    plan_code: str,
) -> dict[str, Any]:
    """The ``TENANT_CREATED`` envelope the tenant registry projection consumes (six tenant keys, no more)."""
    return {
        "operation": TENANT_CREATED,
        "correlation_id": str(correlation_id),
        "payload": {
            "tenant": {
                "tenant_id": str(tenant_id),
                "tenant_slug": tenant_slug,
                "name": name,
                "status": status,
                "created_at": created_at.isoformat(),
                "plan_code": plan_code,
            }
        },
    }


class AuthProvisionPostgres:
    def __init__(
        self,
        *,
        pool: asyncpg.Pool | None = None,
        dsn_resolver: Callable[[], Awaitable[str]] | None = None,
        max_pool_size: int = 2,
        query_timeout_seconds: float = 10.0,
    ) -> None:
        self._pool = pool
        self._dsn_resolver = dsn_resolver
        self._max_pool_size = max_pool_size
        self._timeout = query_timeout_seconds

    async def _get_pool(self) -> asyncpg.Pool:
        if self._pool is None:
            if self._dsn_resolver is None:
                raise AuthProvisionStoreUnavailableError("no database secret")
            self._pool = await asyncpg.create_pool(
                dsn=await self._dsn_resolver(),
                min_size=1,
                max_size=self._max_pool_size,
                command_timeout=self._timeout,
            )
        return self._pool

    async def close(self) -> None:
        if self._pool is not None:
            await self._pool.close()
            self._pool = None

    async def effective_role(self) -> ModelEffectiveDatabaseRole:
        """The role this runtime's connection runs as, read from the database session itself."""
        try:
            pool = await self._get_pool()
            record = await pool.fetchrow(_EFFECTIVE_ROLE)
        except AuthProvisionStoreUnavailableError:
            raise
        except (
            asyncpg.PostgresError,
            asyncpg.InterfaceError,
            OSError,
            TimeoutError,
        ) as exc:
            raise AuthProvisionStoreUnavailableError(type(exc).__name__) from None
        if record is None:
            raise AuthProvisionStoreUnavailableError("effective role unreadable")
        return ModelEffectiveDatabaseRole(
            role_name=record["role_name"],
            is_superuser=record["is_superuser"],
            bypasses_rls=record["bypasses_rls"],
        )

    async def find_by_sub(self, sub: str) -> ModelProvisionTenantRow | None:
        try:
            pool = await self._get_pool()
            record = await pool.fetchrow(_BY_SUB, sub)
        except AuthProvisionStoreUnavailableError:
            raise
        except (
            asyncpg.PostgresError,
            asyncpg.InterfaceError,
            OSError,
            TimeoutError,
        ) as exc:
            raise AuthProvisionStoreUnavailableError(type(exc).__name__) from None
        return None if record is None else _row(record)

    async def create_for_sub(
        self, *, sub: str, email: str, candidate_slug: str, fallback_slug: str
    ) -> tuple[ModelProvisionTenantRow, bool]:
        try:
            pool = await self._get_pool()
            async with pool.acquire() as connection, connection.transaction():
                await connection.execute(_LOCK, f"provision:{sub}")
                earlier = await connection.fetchrow(_BY_SUB, sub)
                if earlier is not None:
                    return _row(earlier), False
                slug = candidate_slug
                if await connection.fetchrow(_SLUG_TAKEN, slug):
                    slug = fallback_slug
                inserted = await connection.fetchrow(_INSERT, slug, email, sub)
                if inserted is None:
                    raced = await connection.fetchrow(_BY_SUB, sub)
                    if raced is None:
                        raise AuthProvisionStoreUnavailableError("insert refused")
                    return _row(raced), False
                plan = await connection.fetchrow(_DEFAULT_PLAN)
                if plan is None:
                    raise AuthProvisionStoreUnavailableError("no default plan tier")
                await connection.execute(
                    _INSERT_PLAN, inserted["tenant_id"], plan["code"]
                )
                envelope = tenant_created_envelope(
                    correlation_id=inserted["tenant_id"],
                    tenant_id=inserted["tenant_id"],
                    tenant_slug=inserted["tenant_slug"],
                    name=inserted["name"],
                    status=inserted["provisioning_state"],
                    created_at=inserted["created_at"],
                    plan_code=plan["code"],
                )
                await connection.execute(
                    _INSERT_OUTBOX, TENANT_EVENTS_TOPIC, json.dumps(envelope)
                )
                return _row(inserted), True
        except AuthProvisionStoreUnavailableError:
            raise
        except (
            asyncpg.PostgresError,
            asyncpg.InterfaceError,
            OSError,
            TimeoutError,
        ) as exc:
            raise AuthProvisionStoreUnavailableError(type(exc).__name__) from None

    async def record_patch_result(self, *, tenant_id: UUID, error: str | None) -> None:
        try:
            pool = await self._get_pool()
            if error is None:
                await pool.execute(_PATCH_OK, tenant_id)
            else:
                await pool.execute(_PATCH_FAILED, tenant_id, error)
        except AuthProvisionStoreUnavailableError:
            raise
        except (
            asyncpg.PostgresError,
            asyncpg.InterfaceError,
            OSError,
            TimeoutError,
        ) as exc:
            raise AuthProvisionStoreUnavailableError(type(exc).__name__) from None

    async def mark_failed(self, *, tenant_id: UUID, reason: str) -> None:
        try:
            pool = await self._get_pool()
            await pool.execute(_MARK_FAILED, tenant_id, reason)
        except AuthProvisionStoreUnavailableError:
            raise
        except (
            asyncpg.PostgresError,
            asyncpg.InterfaceError,
            OSError,
            TimeoutError,
        ) as exc:
            raise AuthProvisionStoreUnavailableError(type(exc).__name__) from None

    async def store_bootstrap_token(
        self,
        *,
        token: str,
        tenant_id: UUID,
        tenant_slug: str,
        sub: str,
        expires_at: datetime,
    ) -> None:
        try:
            pool = await self._get_pool()
            await pool.execute(
                _STORE_TOKEN, token, tenant_id, tenant_slug, sub, expires_at
            )
        except AuthProvisionStoreUnavailableError:
            raise
        except (
            asyncpg.PostgresError,
            asyncpg.InterfaceError,
            OSError,
            TimeoutError,
        ) as exc:
            raise AuthProvisionStoreUnavailableError(type(exc).__name__) from None
