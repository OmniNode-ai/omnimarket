# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ``tenants`` table operations POST /v1/auth/provision needs."""

from __future__ import annotations

from datetime import datetime
from typing import Protocol, runtime_checkable
from uuid import UUID

from omnimarket.nodes.node_auth_provision_effect.models.model_auth_provision import (
    ModelEffectiveDatabaseRole,
    ModelProvisionTenantRow,
)


@runtime_checkable
class ProtocolAuthProvisionStore(Protocol):
    async def effective_role(self) -> ModelEffectiveDatabaseRole:
        """The database role the runtime's connection runs as, read from inside the runtime."""
        ...

    async def find_by_sub(self, sub: str) -> ModelProvisionTenantRow | None: ...

    async def create_for_sub(
        self, *, sub: str, email: str, candidate_slug: str, fallback_slug: str
    ) -> tuple[ModelProvisionTenantRow, bool]:
        """Insert the tenant, its default plan and its created event in one transaction.

        Returns the row and whether this call created it; a caller that lost a race for the same ``sub``
        gets the winner's row and ``False``. Never a second tenant for one ``sub``.
        """
        ...

    async def record_patch_result(self, *, tenant_id: UUID, error: str | None) -> None:
        """A success sets the tenant active; a failure records the error and counts the attempt."""
        ...

    async def mark_failed(self, *, tenant_id: UUID, reason: str) -> None: ...

    async def store_bootstrap_token(
        self,
        *,
        token: str,
        tenant_id: UUID,
        tenant_slug: str,
        sub: str,
        expires_at: datetime,
    ) -> None: ...


__all__: list[str] = ["ProtocolAuthProvisionStore"]
