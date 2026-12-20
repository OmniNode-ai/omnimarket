# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The tenant's own model list: which of its connected machines serves a model.

The machine directory (``SessionRuntimeDirectory``) says which machines a tenant holds; the same session events carry the
models each machine serves. A machine answers only while the directory holds it for that tenant.
"""

from __future__ import annotations

from typing import Protocol


class ProtocolRuntimeDirectory(Protocol):
    """The machines a tenant currently holds and the models each of them serves."""

    async def runtimes_for(self, tenant_id: str) -> frozenset[str]: ...

    async def models_for(self, tenant_id: str, runtime_id: str) -> frozenset[str]: ...


class TenantRuntimeModels:
    """Answers ``ProtocolUserRuntimeModels`` from the machine directory's session-event model lists."""

    def __init__(self, directory: ProtocolRuntimeDirectory) -> None:
        self._directory = directory

    async def runtime_for(self, tenant_id: str | None, model: str) -> str | None:
        if tenant_id is None:
            return None
        for runtime_id in sorted(await self._directory.runtimes_for(tenant_id)):
            if model in await self._directory.models_for(tenant_id, runtime_id):
                return runtime_id
        return None


__all__ = ["ProtocolRuntimeDirectory", "TenantRuntimeModels"]
