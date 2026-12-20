# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The tenant's own model list: which of its connected machines serves a model.

The machine directory (``SessionRuntimeDirectory``) says which machines a tenant holds; the model list is injected and
says which models each of them serves. A machine answers only while the directory holds it for that tenant.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Protocol


class ProtocolRuntimeDirectory(Protocol):
    """Whether a tenant currently holds a machine."""

    async def holds(self, tenant_id: str, runtime_id: str) -> bool: ...


class TenantRuntimeModels:
    """Answers ``ProtocolUserRuntimeModels`` from an injected model list and a machine directory."""

    def __init__(
        self,
        directory: ProtocolRuntimeDirectory,
        served: Mapping[str, Mapping[str, frozenset[str]]],
    ) -> None:
        self._directory = directory
        self._served = served

    async def runtime_for(self, tenant_id: str | None, model: str) -> str | None:
        if tenant_id is None:
            return None
        for runtime_id, models in self._served.get(tenant_id, {}).items():
            if model in models and await self._directory.holds(tenant_id, runtime_id):
                return runtime_id
        return None


__all__ = ["ProtocolRuntimeDirectory", "TenantRuntimeModels"]
