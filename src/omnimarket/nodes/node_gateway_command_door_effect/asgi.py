# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The mounted ASGI app: HTTP to handler, nothing more.

Routes under the mount prefix: GET /pull (the runtime's long-poll), POST /send (the cloud side addresses a runtime),
POST /result (the runtime answers), GET /result (the sender reads the answer). Every route verifies the bearer token
first; the tenant is whatever the verified claim says.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, MutableMapping
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

import yaml

from omnimarket.models.model_gateway_tenant import (
    ModelTenantBinding,
)
from omnimarket.nodes.node_gateway_batch_ingest_effect.claims_jwks import LabJwksClaims
from omnimarket.nodes.node_gateway_batch_ingest_effect.protocols.protocol_tenant_bindings import (
    ProtocolTenantBindings,
)
from omnimarket.nodes.node_gateway_batch_ingest_effect.protocols.protocol_tenant_claims import (
    ClaimsRefusedError,
    ProtocolTenantClaims,
)
from omnimarket.nodes.node_gateway_command_door_effect.handlers.handler_gateway_command_door import (
    HandlerGatewayCommandDoor,
)
from omnimarket.nodes.node_gateway_command_door_effect.models.model_command_door import (
    ModelDoorResponse,
)
from omnimarket.nodes.node_gateway_command_door_effect.overlay import (
    ModelCommandDoorDefaults,
    ModelCommandDoorOverlay,
    load_overlay,
)
from omnimarket.nodes.node_gateway_command_door_effect.store import CommandStore

_Scope = MutableMapping[str, Any]
_Message = MutableMapping[str, Any]
_Receive = Callable[[], Awaitable[_Message]]
_Send = Callable[[_Message], Awaitable[None]]

CONTRACT_PATH = Path(__file__).with_name("contract.yaml")


def mount_ceiling() -> tuple[str, int]:
    mount = yaml.safe_load(CONTRACT_PATH.read_text(encoding="utf-8"))["http_mount"]
    return str(mount["path_prefix"]), int(mount["max_body_bytes"])


class OverlayBindings(ProtocolTenantBindings):
    def __init__(self, overlay: ModelCommandDoorOverlay) -> None:
        self._by_id = {t.tenant_id: t for t in overlay.tenants}
        self._by_slug = {t.tenant_slug: t for t in overlay.tenants}

    def binding_for(self, tenant_id: str) -> ModelTenantBinding | None:
        return self._by_id.get(tenant_id)

    def holder_of_slug(self, tenant_slug: str) -> ModelTenantBinding | None:
        return self._by_slug.get(tenant_slug)


async def _respond(send: _Send, response: ModelDoorResponse) -> None:
    payload = (
        b""
        if response.body is None
        else json.dumps(response.body, separators=(",", ":")).encode("utf-8")
    )
    headers = [(b"content-length", str(len(payload)).encode())]
    if payload:
        headers.append((b"content-type", b"application/json"))
    await send(
        {
            "type": "http.response.start",
            "status": response.status_code,
            "headers": headers,
        }
    )
    await send({"type": "http.response.body", "body": payload})


def _error(status: int, reason: str) -> ModelDoorResponse:
    return ModelDoorResponse(status_code=status, body={"error": reason})


class CommandDoorApp:
    def __init__(
        self,
        *,
        overlay: ModelCommandDoorOverlay,
        claims: ProtocolTenantClaims,
        bindings: ProtocolTenantBindings,
        path_prefix: str,
        mount_max_body_bytes: int,
    ) -> None:
        if overlay.limits.max_body_bytes > mount_max_body_bytes:
            raise ValueError(
                "overlay max_body_bytes exceeds the contract's http_mount max_body_bytes"
            )
        self._limits = overlay.limits
        self._claims = claims
        self._prefix = path_prefix
        self._handler = HandlerGatewayCommandDoor(
            limits=overlay.limits,
            bindings=bindings,
            store=CommandStore(
                lease_s=overlay.limits.lease_s,
                result_ttl_s=overlay.limits.result_ttl_s,
                max_pending_per_runtime=overlay.limits.max_pending_per_runtime,
                max_stored_commands=overlay.limits.max_stored_commands,
            ),
        )

    async def __call__(self, scope: _Scope, receive: _Receive, send: _Send) -> None:
        if scope["type"] == "lifespan":
            while True:
                message = await receive()
                if message["type"] == "lifespan.startup":
                    await send({"type": "lifespan.startup.complete"})
                elif message["type"] == "lifespan.shutdown":
                    await send({"type": "lifespan.shutdown.complete"})
                    return
        elif scope["type"] == "http":
            await _respond(send, await self._route(scope, receive))

    async def _route(self, scope: _Scope, receive: _Receive) -> ModelDoorResponse:
        path, method = str(scope["path"]), str(scope["method"])
        route = (
            path.removeprefix(self._prefix) if path.startswith(self._prefix) else None
        )
        allowed = {
            "/pull": ("GET",),
            "/send": ("POST",),
            "/result": ("GET", "POST"),
        }
        if route not in allowed:
            return _error(404, "not-found")
        if method not in allowed[route]:
            return _error(405, "method-not-allowed")
        headers = {k.decode("latin-1").lower(): v for k, v in scope["headers"]}
        scheme, _, token = (
            headers.get("authorization", b"").decode("latin-1").partition(" ")
        )
        if scheme.lower() != "bearer" or not token.strip():
            return _error(401, "authorization-missing")
        try:
            claims = self._claims.verify(token.strip())
        except ClaimsRefusedError as exc:
            return _error(401, exc.reason)
        query = parse_qs(scope.get("query_string", b"").decode("latin-1"))

        def one(name: str) -> str:
            return str(query.get(name, [""])[0])

        if method == "GET":
            return await self._get_routes()[route](claims, one)
        body = await self._read_body(receive)
        if body is None:
            return _error(413, "body-too-large")
        try:
            document = json.loads(body)
        except ValueError:
            return _error(400, "json-invalid")
        post_routes = {
            "/send": self._handler.send,
            "/result": self._handler.post_result,
        }
        return await post_routes[route](claims, document)

    def _get_routes(
        self,
    ) -> dict[str, Callable[[Any, Any], Awaitable[ModelDoorResponse]]]:
        async def pull(claims: Any, one: Any) -> ModelDoorResponse:
            try:
                wait = float(one("wait") or 0)
            except ValueError:
                return _error(422, "wait-invalid")
            return await self._handler.pull(claims, one("runtime_id"), wait)

        async def result(claims: Any, one: Any) -> ModelDoorResponse:
            return await self._handler.get_result(claims, one("command_id"))

        return {"/pull": pull, "/result": result}

    async def _read_body(self, receive: _Receive) -> bytes | None:
        body = bytearray()
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return None
            body.extend(message.get("body", b""))
            if len(body) > self._limits.max_body_bytes:
                return None
            if not message.get("more_body", False):
                return bytes(body)


class UnconfiguredApp:
    """Answers 503 until the settings store holds claims and tenants; carries the contract defaults it would run on."""

    def __init__(self, defaults: ModelCommandDoorDefaults) -> None:
        self.defaults = defaults

    async def __call__(self, scope: _Scope, receive: _Receive, send: _Send) -> None:
        if scope["type"] == "lifespan":
            while True:
                message = await receive()
                if message["type"] == "lifespan.startup":
                    await send({"type": "lifespan.startup.complete"})
                elif message["type"] == "lifespan.shutdown":
                    await send({"type": "lifespan.shutdown.complete"})
                    return
        elif scope["type"] == "http":
            await _respond(send, _error(503, "not-configured"))


def create_app(
    *,
    overlay: ModelCommandDoorOverlay | None = None,
    claims: ProtocolTenantClaims | None = None,
    bindings: ProtocolTenantBindings | None = None,
    environ: dict[str, str] | None = None,
) -> CommandDoorApp | UnconfiguredApp:
    """The factory the contract's `http_mount` names; with no arguments the settings store, then a pinned file, then the contract's defaults answer."""
    defaults = ModelCommandDoorDefaults.from_contract()
    loaded = overlay or load_overlay(environ, default=defaults)
    if isinstance(loaded, ModelCommandDoorDefaults):
        return UnconfiguredApp(loaded)
    prefix, ceiling = mount_ceiling()
    resolved_bindings: ProtocolTenantBindings = (
        bindings if bindings is not None else OverlayBindings(loaded)
    )
    return CommandDoorApp(
        overlay=loaded,
        claims=claims or LabJwksClaims(loaded.claims),
        bindings=resolved_bindings,
        path_prefix=prefix,
        mount_max_body_bytes=ceiling,
    )


__all__ = [
    "CommandDoorApp",
    "OverlayBindings",
    "UnconfiguredApp",
    "create_app",
    "mount_ceiling",
]
