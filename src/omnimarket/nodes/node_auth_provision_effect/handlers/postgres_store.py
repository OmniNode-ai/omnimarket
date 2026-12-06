# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The tenants table of the identity database, keyed by created_by_sub.

get_or_create runs in one transaction under a per-subject advisory lock, so a retried or
concurrent sign-in finds the row the first call wrote; the unique partial index on
created_by_sub is the second guard. The pool is made on first use from the logical DSN secret.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence

import asyncpg

from omnimarket.models.model_bearer_subject import ModelBearerSubject
from omnimarket.models.model_provisioned_tenant import ModelProvisionedTenant
from omnimarket.protocols.protocol_provision_store import ProvisionStoreUnavailableError

_LOCK = "SELECT pg_advisory_xact_lock(hashtextextended($1, 0))"
_BY_SUB = """
SELECT tenant_id, tenant_slug, provisioning_state FROM tenants WHERE created_by_sub = $1 LIMIT 1
"""
_INSERT = """
INSERT INTO tenants (tenant_slug, slug, name, owner_email, created_by_sub, provisioning_state)
VALUES ($1, $1, $1, NULLIF($2, ''), $3, 'NEEDS_KC_PATCH')
ON CONFLICT DO NOTHING
RETURNING tenant_id, tenant_slug, provisioning_state
"""


def _model(row: asyncpg.Record) -> ModelProvisionedTenant:
    return ModelProvisionedTenant(
        tenant_id=row["tenant_id"],
        tenant_slug=row["tenant_slug"],
        provisioning_state=row["provisioning_state"],
    )


class PostgresProvisionStore:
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
        self._max = max_pool_size
        self._timeout = query_timeout_seconds

    async def _get_pool(self) -> asyncpg.Pool:
        if self._pool is None:
            if self._dsn_resolver is None:
                raise ProvisionStoreUnavailableError("no database secret is configured")
            self._pool = await asyncpg.create_pool(
                dsn=await self._dsn_resolver(),
                min_size=1,
                max_size=self._max,
                command_timeout=self._timeout,
            )
        return self._pool

    async def get_or_create(
        self, subject: ModelBearerSubject, slug_candidates: Sequence[str]
    ) -> ModelProvisionedTenant:
        try:
            pool = await self._get_pool()
            async with pool.acquire() as conn, conn.transaction():
                await conn.execute(_LOCK, subject.sub)
                found = await conn.fetchrow(_BY_SUB, subject.sub)
                if found is not None:
                    return _model(found)
                for slug in slug_candidates:
                    inserted = await conn.fetchrow(
                        _INSERT, slug, subject.email, subject.sub
                    )
                    if inserted is not None:
                        return _model(inserted)
                raise ProvisionStoreUnavailableError("no free tenant slug")
        except ProvisionStoreUnavailableError:
            raise
        except (
            asyncpg.PostgresError,
            asyncpg.InterfaceError,
            OSError,
            TimeoutError,
        ) as exc:
            raise ProvisionStoreUnavailableError(type(exc).__name__) from None
