# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The tenant's own model list: which of its connected machines serves a model.

The machine directory (``SessionRuntimeDirectory``) says which machines a tenant holds; the same session events carry the
models each machine serves. A machine answers only while the directory holds it for that tenant.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Protocol, cast

from omnibase_core.errors.error_service_resolution import ServiceResolutionError

from omnimarket.handlers.tenant_runtime_sessions import (
    SessionRuntimeDirectory,
)
from omnimarket.models.model_tenant_machine_model import ModelTenantMachineModel
from omnimarket.nodes.node_gateway_batch_pull_effect.overlay import load_settings
from omnimarket.protocols.protocol_bus_record_reader import ProtocolBusRecordReader

if TYPE_CHECKING:
    from omnibase_core.container import ModelONEXContainer

logger = logging.getLogger(__name__)


class ProtocolRuntimeDirectory(Protocol):
    """The machines a tenant currently holds and the models each of them serves."""

    async def runtimes_for(self, tenant_id: str) -> frozenset[str]: ...

    async def models_for(self, tenant_id: str, runtime_id: str) -> frozenset[str]: ...

    async def models_by_runtime(self, tenant_id: str) -> dict[str, tuple[str, ...]]: ...

    async def away_machine(self, tenant_id: str) -> str | None: ...


class TenantRuntimeModels:
    """Answers ``ProtocolUserRuntimeModels`` and ``ProtocolTenantServedModels`` from the machine directory."""

    def __init__(self, directory: ProtocolRuntimeDirectory) -> None:
        self._directory = directory

    async def runtime_for(self, tenant_id: str | None, model: str) -> str | None:
        if tenant_id is None:
            return None
        for runtime_id in sorted(await self._directory.runtimes_for(tenant_id)):
            if model in await self._directory.models_for(tenant_id, runtime_id):
                return runtime_id
        return None

    async def machine_model(
        self, tenant_id: str | None
    ) -> ModelTenantMachineModel | None:
        """The first model, in machine then model name order, that a machine of the tenant serves."""
        if tenant_id is None:
            return None
        held = await self._directory.models_by_runtime(tenant_id)
        return next(
            (
                ModelTenantMachineModel(runtime_id=runtime_id, model=model)
                for runtime_id, models in held.items()
                for model in models
            ),
            None,
        )

    async def away_machine(self, tenant_id: str | None) -> str | None:
        """The tenant's machine that went away, or None when the caller has no tenant or none went away."""
        if tenant_id is None:
            return None
        return await self._directory.away_machine(tenant_id)


async def container_tenant_runtime_models(
    container: ModelONEXContainer,
) -> TenantRuntimeModels | None:
    """The tenant machine model list over the bus record reader ``container`` holds, or None when it holds none.

    The session topic and window are the batch pull node's settings, so the list, the pull door and every other reader
    of the list agree about which machines a tenant holds.
    """
    registry = container.service_registry
    if registry is None:
        return None
    interface: type[object] = ProtocolBusRecordReader
    try:
        reader = cast(
            "ProtocolBusRecordReader", await registry.resolve_service(interface)
        )
    except ServiceResolutionError as exc:
        logger.info(
            "no bus record reader in the container, so no tenant machine list (%s)",
            type(exc).__name__,
        )
        return None
    settings = load_settings()
    logger.info(
        "tenant machine list built from %s (window %ss)",
        settings.session_topic,
        settings.attached_window_s,
    )
    return TenantRuntimeModels(
        SessionRuntimeDirectory(
            reader,
            topic=settings.session_topic,
            window_s=settings.attached_window_s,
            away_window_s=settings.away_window_s,
        )
    )


__all__ = [
    "ProtocolRuntimeDirectory",
    "TenantRuntimeModels",
    "container_tenant_runtime_models",
]
