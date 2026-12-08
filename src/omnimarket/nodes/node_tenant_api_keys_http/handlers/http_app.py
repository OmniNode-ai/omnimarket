# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""ASGI factory loaded by the runtime's contract-owned HTTP mount (/v1/api-keys)."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from omnimarket.nodes.node_tenant_api_keys_http.handlers.caller_identity import (
    TenantKeyOrBearerIdentity,
)
from omnimarket.nodes.node_tenant_api_keys_http.handlers.handler_tenant_api_keys import (
    HandlerTenantApiKeys,
)
from omnimarket.nodes.node_tenant_api_keys_http.handlers.http_dependencies import (
    load_routes,
    load_settings,
)
from omnimarket.nodes.node_tenant_api_keys_http.handlers.store_postgres import (
    PostgresTenantApiKeysStore,
)
from omnimarket.nodes.node_tenant_api_keys_http.models.model_tenant_api_keys_http import (
    EnumTenantApiKeysOperation,
    ModelTenantApiKeysRequest,
    ModelTenantApiKeysRoute,
)
from omnimarket.nodes.node_tenant_api_keys_http.protocols.protocol_tenant_api_keys_store import (
    ProtocolTenantApiKeysStore,
)
from omnimarket.protocols.protocol_http_tenant_identity import (
    ProtocolHttpTenantIdentity,
)

_MAX_BODY_BYTES = 4096


def _endpoint(
    handler: HandlerTenantApiKeys,
    route: ModelTenantApiKeysRoute,
    default_limit: int,
) -> Callable[[Request], Awaitable[JSONResponse]]:
    async def serve(request: Request) -> JSONResponse:
        body: bytes | None = None
        if route.operation is EnumTenantApiKeysOperation.CREATE:
            body = await request.body()
            if len(body) > _MAX_BODY_BYTES:
                return JSONResponse(
                    status_code=413, content={"detail": "request body too large"}
                )
        try:
            limit = int(request.query_params.get("limit", default_limit))
            offset = int(request.query_params.get("offset", 0))
        except ValueError:
            return JSONResponse(
                status_code=422, content={"detail": "limit and offset must be integers"}
            )
        answer = await handler.handle(
            ModelTenantApiKeysRequest(
                operation=route.operation,
                headers=dict(request.headers),
                body=body,
                key_id=request.path_params.get("key_id"),
                limit=limit,
                offset=offset,
            )
        )
        return JSONResponse(status_code=answer.status_code, content=answer.body)

    return serve


def create_app(
    *,
    store: ProtocolTenantApiKeysStore | None = None,
    identity: ProtocolHttpTenantIdentity | None = None,
) -> FastAPI:
    """Build the mount without opening a connection or resolving a secret.

    With no arguments (the runtime's call) the key store reads its DSN from the environment variable the contract names
    and the caller is resolved from a bearer token (the node's overlay document) or a tenant key.
    """
    settings = load_settings()
    bound_store: ProtocolTenantApiKeysStore = store or PostgresTenantApiKeysStore(
        dsn_env=settings.dsn_env
    )
    handler = HandlerTenantApiKeys(
        store=bound_store,
        identity=identity
        or TenantKeyOrBearerIdentity(
            store=bound_store, header=settings.header, prefix=settings.prefix
        ),
        settings=settings,
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        try:
            yield
        finally:
            await bound_store.close()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    for route in load_routes():
        app.add_api_route(
            route.path,
            _endpoint(handler, route, settings.default_limit),
            methods=[route.method],
        )
    return app


__all__: list[str] = ["create_app"]
