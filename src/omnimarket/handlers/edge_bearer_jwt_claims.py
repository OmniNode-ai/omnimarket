# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Verify a bearer token against the issuer's keys and return its claims, with no tenant claim required.

For a route that serves a user who has no tenant yet (first sign-in). A request with no bearer token, or a token that fails
signature, issuer, audience or expiry checks, verifies to ``None``; an unreadable key set raises, so the edge never serves
a caller it could not judge.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from typing import Any

import jwt

from omnimarket.models.model_edge_identity_overlay import ModelEdgeIdentityOverlay
from omnimarket.protocols.protocol_signing_key_provider import (
    ProtocolSigningKeyProvider,
)


class BearerJwtClaimsVerifier:
    def __init__(
        self, overlay: ModelEdgeIdentityOverlay, keys: ProtocolSigningKeyProvider
    ) -> None:
        self._overlay = overlay
        self._keys = keys

    async def verify(self, headers: Mapping[str, str]) -> Mapping[str, Any] | None:
        authorization = next(
            (v for k, v in headers.items() if k.lower() == "authorization"), ""
        )
        scheme, _, token = authorization.partition(" ")
        token = token.strip()
        if scheme.lower() != "bearer" or not token:
            return None
        try:
            key = await asyncio.to_thread(self._keys.signing_key_for, token)
            claims: Mapping[str, Any] = jwt.decode(
                token,
                key,
                algorithms=list(self._overlay.algorithms),
                audience=self._overlay.audience,
                issuer=self._overlay.issuer,
                leeway=self._overlay.leeway_seconds,
                options={"require": ["exp", "iss", "aud", "sub"]},
            )
        except jwt.PyJWTError:
            return None
        return claims


__all__: list[str] = ["BearerJwtClaimsVerifier"]
