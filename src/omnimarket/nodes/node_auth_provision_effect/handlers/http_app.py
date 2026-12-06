# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""ASGI factory loaded by the runtime's contract-owned HTTP mount (POST /v1/auth/provision)."""

from __future__ import annotations

import logging
from pathlib import Path

import yaml
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from omnimarket.handlers.node_overlay_reader import NodeOverlayError
from omnimarket.nodes.node_auth_provision_effect.handlers.auth_provision_postgres import (
    AuthProvisionStoreUnavailableError,
)
from omnimarket.nodes.node_auth_provision_effect.handlers.handler_auth_provision import (
    HandlerAuthProvision,
)
from omnimarket.nodes.node_auth_provision_effect.models.model_auth_provision import (
    ModelAuthProvisionRequest,
)
from omnimarket.nodes.node_auth_provision_effect.overlay import (
    OverlayKeycloakPatcher,
    build_store,
    build_verifier,
    load_overlay,
)
from omnimarket.nodes.node_auth_provision_effect.protocols.protocol_auth_provision_store import (
    ProtocolAuthProvisionStore,
)
from omnimarket.nodes.node_auth_provision_effect.protocols.protocol_keycloak_user_patcher import (
    ProtocolKeycloakUserPatcher,
)
from omnimarket.nodes.node_auth_provision_effect.protocols.protocol_verified_claims import (
    ProtocolVerifiedClaims,
)
from omnimarket.protocols.protocol_signing_key_provider import (
    SigningKeyUnavailableError,
)

logger = logging.getLogger(__name__)

CONTRACT_PATH = Path(__file__).resolve().parents[1] / "contract.yaml"
UNBOUND_DETAIL = "OIDC authentication is not configured"


def _bind(
    verifier: ProtocolVerifiedClaims | None,
    store: ProtocolAuthProvisionStore | None,
    patcher: ProtocolKeycloakUserPatcher | None,
) -> tuple[
    ProtocolVerifiedClaims, ProtocolAuthProvisionStore, ProtocolKeycloakUserPatcher
]:
    if verifier and store and patcher:
        return verifier, store, patcher
    overlay = load_overlay()
    return (
        verifier or build_verifier(overlay),
        store or build_store(overlay),
        patcher or OverlayKeycloakPatcher(overlay),
    )


def create_app(
    *,
    verifier: ProtocolVerifiedClaims | None = None,
    store: ProtocolAuthProvisionStore | None = None,
    patcher: ProtocolKeycloakUserPatcher | None = None,
) -> FastAPI:
    """Build the mount without connecting to a database or resolving a secret.

    Dependencies not given by argument come from the node's overlay, loaded on the first request: with no
    overlay every request is refused with 503, never served unauthenticated.
    """
    route = yaml.safe_load(CONTRACT_PATH.read_text(encoding="utf-8"))["http_route"]
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    bound: list[HandlerAuthProvision] = []
    verifiers: list[ProtocolVerifiedClaims] = []

    def _handler() -> tuple[ProtocolVerifiedClaims, HandlerAuthProvision]:
        if not bound:
            v, s, p = _bind(verifier, store, patcher)
            verifiers.append(v)
            bound.append(HandlerAuthProvision(store=s, patcher=p))
        return verifiers[0], bound[0]

    async def serve(request: Request) -> JSONResponse:
        try:
            claims_verifier, handler = _handler()
        except NodeOverlayError:
            return JSONResponse(status_code=503, content={"detail": UNBOUND_DETAIL})
        try:
            claims = await claims_verifier.verify(dict(request.headers))
        except SigningKeyUnavailableError:
            return JSONResponse(status_code=503, content={"detail": UNBOUND_DETAIL})
        if claims is None:
            return JSONResponse(
                status_code=401, content={"detail": "Invalid or expired token"}
            )
        sub = str(claims.get("sub") or "")
        if not sub:
            return JSONResponse(
                status_code=400, content={"detail": "Token missing 'sub' claim"}
            )
        email = str(claims.get("email") or claims.get("preferred_username") or "")
        try:
            answer = await handler.handle(
                ModelAuthProvisionRequest(
                    sub=sub,
                    email=email,
                    email_verified=bool(claims.get("email_verified", False)),
                )
            )
        except AuthProvisionStoreUnavailableError:
            logger.warning("auth provision: identity store unavailable")
            return JSONResponse(
                status_code=503, content={"detail": "Identity store unavailable"}
            )
        return JSONResponse(status_code=answer.status_code, content=answer.body)

    app.add_api_route(route["path"], serve, methods=list(route["methods"]))
    return app
