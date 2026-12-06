# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Verify a Keycloak bearer token and name its subject, with no tenant claim required.

Same overlay, issuer, audience and signing keys as the tenant resolver; only the claims
read differ, because a first sign-in has no tenant yet.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping

import jwt
from pydantic import ValidationError

from omnimarket.handlers.edge_bearer_jwt_identity import JwksSigningKeyProvider
from omnimarket.handlers.node_overlay_reader import (
    NodeOverlayError,
    NodeOverlayNotFoundError,
    load_structured_overlay,
)
from omnimarket.models.model_bearer_subject import ModelBearerSubject
from omnimarket.models.model_edge_identity_overlay import ModelEdgeIdentityOverlay
from omnimarket.protocols.protocol_bearer_subject_resolver import (
    ProtocolBearerSubjectResolver,
)
from omnimarket.protocols.protocol_signing_key_provider import (
    ProtocolSigningKeyProvider,
)

logger = logging.getLogger(__name__)


class SubjectResolverNotBoundError(RuntimeError):
    """No overlay document supplies the resolver."""


class BearerSubjectResolver:
    """Resolve the subject from ``Authorization: Bearer <jwt>``."""

    def __init__(
        self, overlay: ModelEdgeIdentityOverlay, keys: ProtocolSigningKeyProvider
    ) -> None:
        self._overlay = overlay
        self._keys = keys

    async def resolve(self, headers: Mapping[str, str]) -> ModelBearerSubject | None:
        authorization = next(
            (v for k, v in headers.items() if k.lower() == "authorization"), ""
        )
        scheme, _, token = authorization.partition(" ")
        token = token.strip()
        if scheme.lower() != "bearer" or not token:
            return None
        try:
            key = await asyncio.to_thread(self._keys.signing_key_for, token)
            claims = jwt.decode(
                token,
                key,
                algorithms=list(self._overlay.algorithms),
                audience=self._overlay.audience,
                issuer=self._overlay.issuer,
                leeway=self._overlay.leeway_seconds,
                options={"require": ["exp", "iss", "aud", "sub"]},
            )
            return ModelBearerSubject(
                sub=str(claims["sub"]),
                email=str(
                    claims.get("email") or claims.get("preferred_username") or ""
                ),
                email_verified=bool(claims.get("email_verified", False)),
            )
        except (jwt.PyJWTError, KeyError, ValidationError):
            return None


_CACHE: dict[str, ProtocolBearerSubjectResolver] = {}


class OverlayBoundSubjectResolver:
    """Builds the resolver from the node's own overlay document on first use."""

    def __init__(self, overlay_id: str) -> None:
        self._overlay_id = overlay_id

    async def resolve(self, headers: Mapping[str, str]) -> ModelBearerSubject | None:
        resolver = _CACHE.get(self._overlay_id)
        if resolver is None:
            try:
                overlay = load_structured_overlay(
                    self._overlay_id, ModelEdgeIdentityOverlay
                )
            except (NodeOverlayNotFoundError, NodeOverlayError):
                raise SubjectResolverNotBoundError(self._overlay_id) from None
            resolver = BearerSubjectResolver(overlay, JwksSigningKeyProvider(overlay))
            _CACHE[self._overlay_id] = resolver
        return await resolver.resolve(headers)


__all__: list[str] = [
    "BearerSubjectResolver",
    "OverlayBoundSubjectResolver",
    "SubjectResolverNotBoundError",
]
