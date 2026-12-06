# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""ASGI factory loaded by the runtime's contract-owned HTTP mount."""

from __future__ import annotations

from pathlib import Path

import yaml
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from omnimarket.handlers.container.container_tenant_read_dependencies import (
    bound_identity,
)
from omnimarket.handlers.edge_overlay_identity import OverlayBoundTenantIdentity
from omnimarket.handlers.tenant_projection_read.http_gate import authenticate
from omnimarket.models.model_http_tenant_identity import ModelHttpTenantIdentity
from omnimarket.models.model_tenant_delegation_projection import (
    ModelTenantReadHttpResponse,
)
from omnimarket.nodes.node_whoami_read_effect.handlers.handler_whoami_read import (
    HandlerWhoamiRead,
)
from omnimarket.nodes.node_whoami_read_effect.models.model_whoami import (
    ModelWhoamiRequest,
)
from omnimarket.protocols.protocol_http_tenant_identity import (
    ProtocolHttpTenantIdentity,
)

CONTRACT_PATH = Path(__file__).resolve().parents[1] / "contract.yaml"
OVERLAY_ID = "node_whoami_read_effect"


def create_app(*, identity: ProtocolHttpTenantIdentity | None = None) -> FastAPI:
    """Build the mount without connecting to anything; no identity bound refuses every request."""
    route = yaml.safe_load(CONTRACT_PATH.read_text(encoding="utf-8"))["http_route"]
    handler = HandlerWhoamiRead()
    resolver = identity or bound_identity() or OverlayBoundTenantIdentity(OVERLAY_ID)
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    async def serve(request: Request) -> JSONResponse:
        caller = await authenticate(resolver, dict(request.headers))
        if isinstance(caller, ModelTenantReadHttpResponse):
            return JSONResponse(status_code=caller.status_code, content=caller.body)
        assert isinstance(caller, ModelHttpTenantIdentity)
        answer = await handler.handle(
            ModelWhoamiRequest(
                tenant_id=caller.tenant_id, tenant_slug=caller.tenant_slug
            )
        )
        return JSONResponse(status_code=answer.status_code, content=answer.body)

    app.add_api_route(route["path"], serve, methods=list(route["methods"]))
    return app
