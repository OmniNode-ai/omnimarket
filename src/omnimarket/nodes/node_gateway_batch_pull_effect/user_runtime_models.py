# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which of a tenant's connected machines serves a model: the directory of held sessions joined to the tenant's model list."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Protocol


class ProtocolHeldRuntimes(Protocol):
    """The connected-machine directory: whether a tenant holds a machine right now."""

    async def holds(self, tenant_id: str, runtime_id: str) -> bool: ...


class UserRuntimeModels:
    """Answers ``runtime_for`` from an injected model list, narrowed to the machines the tenant holds."""

    def __init__(
        self,
        directory: ProtocolHeldRuntimes,
        models: Mapping[str, Mapping[str, frozenset[str]]],
    ) -> None:
        self._directory = directory
        self._models = models

    async def runtime_for(self, tenant_id: str | None, model: str) -> str | None:
        if tenant_id is None:
            return None
        for runtime_id, served in self._models.get(tenant_id, {}).items():
            if model in served and await self._directory.holds(tenant_id, runtime_id):
                return runtime_id
        return None


__all__ = ["ProtocolHeldRuntimes", "UserRuntimeModels"]
