# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The tenant registry seam: the binding of a tenant id to its slug and status."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from omnimarket.nodes.node_gateway_batch_ingest_effect.models.model_batch_ingest import (
    ModelTenantBinding,
)


@runtime_checkable
class ProtocolTenantBindings(Protocol):
    """Looks a tenant up by id; a registered tenant's token slug must match its row, an unregistered tenant's must be free."""

    def binding_for(self, tenant_id: str) -> ModelTenantBinding | None: ...

    def holder_of_slug(self, tenant_slug: str) -> ModelTenantBinding | None:
        """The registry row that holds this slug, whatever its status; a slug is never shared or reused."""
        ...


__all__ = ["ProtocolTenantBindings"]
