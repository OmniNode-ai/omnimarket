# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Verify a Keycloak bearer token and return its claims; no tenant claim is required."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class ProtocolVerifiedClaims(Protocol):
    async def verify(self, headers: Mapping[str, str]) -> Mapping[str, Any] | None:
        """The claims of a verified bearer token, or ``None`` when absent or invalid."""
        ...


__all__: list[str] = ["ProtocolVerifiedClaims"]
