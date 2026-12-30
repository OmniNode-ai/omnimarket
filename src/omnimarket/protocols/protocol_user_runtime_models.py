# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The seam through which delegation routing learns that a model runs on the user's own runtime."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from omnimarket.models.model_tenant_machine_model import ModelTenantMachineModel


@runtime_checkable
class ProtocolUserRuntimeModels(Protocol):
    """The tenant's own model list: which of its connected runtimes serves a model."""

    async def runtime_for(self, tenant_id: str | None, model: str) -> str | None:
        """The runtime_id serving ``model`` for this tenant, or None when no runtime of the tenant's does."""
        ...


@runtime_checkable
class ProtocolTenantServedModels(Protocol):
    """The models a tenant's connected machines serve, read from their gateway sessions."""

    async def machine_model(
        self, tenant_id: str | None
    ) -> ModelTenantMachineModel | None:
        """The machine and model that answer for the tenant, or None when no attached machine serves a model."""
        ...

    async def away_machine(self, tenant_id: str | None) -> str | None:
        """The tenant's machine that went away, or None when the caller has no tenant or none went away."""
        ...


__all__ = ["ProtocolTenantServedModels", "ProtocolUserRuntimeModels"]
