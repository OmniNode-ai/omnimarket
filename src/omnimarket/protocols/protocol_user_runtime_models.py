# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The seam through which delegation routing learns that a model runs on the user's own runtime."""

from __future__ import annotations

from typing import Protocol, runtime_checkable


@runtime_checkable
class ProtocolUserRuntimeModels(Protocol):
    """The tenant's own model list: which of its connected runtimes serves a model."""

    async def runtime_for(self, tenant_id: str | None, model: str) -> str | None:
        """The runtime_id serving ``model`` for this tenant, or None when no runtime of the tenant's does."""
        ...


__all__ = ["ProtocolUserRuntimeModels"]
