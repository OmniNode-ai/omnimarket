# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Writes the tenant attributes onto a Keycloak user."""

from __future__ import annotations

from typing import Protocol, runtime_checkable
from uuid import UUID


class KeycloakPatchError(RuntimeError):
    """The attributes were not durably visible on the user after the write."""


@runtime_checkable
class ProtocolKeycloakUserPatcher(Protocol):
    async def patch(self, *, sub: str, tenant_id: UUID, tenant_slug: str) -> None:
        """Raise ``KeycloakPatchError`` unless the attributes read back."""
        ...


__all__: list[str] = ["KeycloakPatchError", "ProtocolKeycloakUserPatcher"]
