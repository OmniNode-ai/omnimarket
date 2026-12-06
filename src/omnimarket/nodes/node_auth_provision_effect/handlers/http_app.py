# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""ASGI factory loaded by the runtime's contract-owned HTTP mount."""

from __future__ import annotations

import logging
from pathlib import Path

import yaml
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from omnimarket.handlers.edge_bearer_subject import OverlayBoundSubjectResolver
from omnimarket.nodes.node_auth_provision_effect.handlers.handler_auth_provision import (
    HandlerAuthProvision,
)
from omnimarket.nodes.node_auth_provision_effect.models.model_auth_provision import (
    ModelAuthProvisionRequest,
)
from omnimarket.protocols.protocol_bearer_subject_resolver import (
    ProtocolBearerSubjectResolver,
)
from omnimarket.protocols.protocol_provision_store import ProtocolProvisionStore

logger = logging.getLogger(__name__)
CONTRACT_PATH = Path(__file__).resolve().parents[1] / "contract.yaml"
OVERLAY_ID = "node_auth_provision_effect"


def create_app(
    *,
    subjects: ProtocolBearerSubjectResolver | None = None,
    store: ProtocolProvisionStore | None = None,
) -> FastAPI:
    """Build the mount without connecting; no resolver or store bound refuses with 503."""
    route = yaml.safe_load(CONTRACT_PATH.read_text(encoding="utf-8"))["http_route"]
    resolver = subjects or OverlayBoundSubjectResolver(OVERLAY_ID)
    handler = HandlerAuthProvision(store=store)
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    async def serve(request: Request) -> JSONResponse:
        try:
            subject = await resolver.resolve(dict(request.headers))
        except Exception:
            logger.warning("subject resolver failed; refusing the request")
            return JSONResponse(
                status_code=503,
                content={"detail": "OIDC authentication is not configured"},
            )
        if subject is None:
            return JSONResponse(status_code=401, content={"detail": "Unauthorized"})
        answer = await handler.handle(ModelAuthProvisionRequest(subject=subject))
        return JSONResponse(status_code=answer.status_code, content=answer.body)

    app.add_api_route(route["path"], serve, methods=list(route["methods"]))
    return app
