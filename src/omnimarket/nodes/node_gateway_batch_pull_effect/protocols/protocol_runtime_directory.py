# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ownership seam: whether a machine belongs to a tenant."""

from __future__ import annotations

from typing import Protocol, runtime_checkable


@runtime_checkable
class ProtocolRuntimeDirectory(Protocol):
    """Answers for one tenant only; it never says whose a machine is when it is not that tenant's."""

    async def holds(self, tenant_id: str, runtime_id: str) -> bool: ...


__all__ = ["ProtocolRuntimeDirectory"]
