# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The mounted ASGI app: a thin adapter from HTTP to the handler. It owns no business rule and builds no bus client.

Order of refusal, each before any later work: path and method, header limits (431), the bearer token (401), the query
(422), the in-flight caps (503), then the handler. The token verifier, the tenant registry and the header rules are the
batch ingest door's own.
"""

from __future__ import annotations

import asyncio
from collections import Counter
from collections.abc import Awaitable, Callable, MutableMapping
from typing import Any, cast
from urllib.parse import parse_qsl

from omnibase_infra.models.runtime.model_resolved_dependencies import (
    ModelResolvedDependencies,
)
from pydantic import ValidationError

from omnimarket.handlers.overlay_store.overlay_errors import NodeOverlayNotFoundError
from omnimarket.models.model_gateway_tenant import ModelVerifiedClaims
from omnimarket.nodes.node_gateway_batch_ingest_effect.asgi import (
    BatchIngestApp,
    OverlayBindings,
    UnconfiguredApp,
    claims_for,
)
from omnimarket.nodes.node_gateway_batch_ingest_effect.ingress import (
    IngressRefusedError,
    bearer_token,
    check_headers,
)
from omnimarket.nodes.node_gateway_batch_ingest_effect.overlay import (
    ModelBatchIngestOverlay,
)
from omnimarket.nodes.node_gateway_batch_ingest_effect.protocols.protocol_tenant_claims import (
    ClaimsRefusedError,
    ProtocolTenantClaims,
)
from omnimarket.nodes.node_gateway_batch_pull_effect.handlers.handler_gateway_batch_pull import (
    HandlerGatewayBatchPull,
)
from omnimarket.nodes.node_gateway_batch_pull_effect.models.model_batch_pull import (
    ModelBatchPullRequest,
)
from omnimarket.nodes.node_gateway_batch_pull_effect.overlay import (
    ModelBatchPullSettings,
    contract_document,
    load_caller_rules,
    load_settings,
)
from omnimarket.nodes.node_gateway_batch_pull_effect.runtime_sessions import (
    SessionRuntimeDirectory,
)
from omnimarket.protocols.protocol_bus_record_reader import ProtocolBusRecordReader

_Scope = MutableMapping[str, Any]
_Message = MutableMapping[str, Any]
_Receive = Callable[[], Awaitable[_Message]]
_Send = Callable[[_Message], Awaitable[None]]

QUERY_FIELDS = frozenset({"runtime_id", "cursor", "max_records", "wait"})


def mount_prefix() -> str:
    """The contract's mount path prefix."""
    mount = contract_document()["http_mount"]
    return str(cast("dict[str, object]", mount)["path_prefix"])


def read_query(raw: bytes, claims: ModelVerifiedClaims) -> ModelBatchPullRequest:
    """The query as a pull request; an unknown, repeated or malformed field is refused by name."""
    pairs = parse_qsl(raw.decode("latin-1"), keep_blank_values=True)
    names = [name for name, _ in pairs]
    if len(set(names)) != len(names) or set(names) - QUERY_FIELDS:
        raise IngressRefusedError(422, "query-field-not-allowed")
    try:
        return ModelBatchPullRequest.model_validate({**dict(pairs), "claims": claims})
    except ValidationError as exc:
        field = str(exc.errors(include_input=False)[0]["loc"][0])
        raise IngressRefusedError(422, f"{field.replace('_', '-')}-invalid") from None


class BatchPullApp:
    """One ASGI application; its only mutable state is the count of pulls in flight."""

    def __init__(
        self,
        *,
        settings: ModelBatchPullSettings,
        caller_rules: ModelBatchIngestOverlay,
        claims: ProtocolTenantClaims,
        handler: HandlerGatewayBatchPull,
        path_prefix: str,
    ) -> None:
        self._settings = settings
        self._caller_rules = caller_rules
        self._claims = claims
        self._handler = handler
        self._path_prefix = path_prefix
        self._inflight: Counter[str] = Counter()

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
            await self._http(scope, send)

    async def _http(self, scope: _Scope, send: _Send) -> None:
        respond = BatchIngestApp.respond
        if scope["path"] != self._path_prefix:
            await respond(send, 404, {"error": "not-found"})
            return
        if scope["method"] != "GET":
            await respond(send, 405, {"error": "method-not-allowed"})
            return
        try:
            headers = check_headers(list(scope["headers"]), self._caller_rules)
            token = bearer_token(headers)
            # Off the event loop: the issuer's verifier fetches its key set with a blocking call.
            claims = await asyncio.to_thread(self._claims.verify, token)
            request = read_query(scope.get("query_string", b""), claims)
        except IngressRefusedError as exc:
            await respond(send, exc.status, {"error": exc.reason})
            return
        except ClaimsRefusedError as exc:
            await respond(send, 401, {"error": exc.reason})
            return
        tenant = claims.tenant_id
        if (
            self._inflight.total() >= self._settings.max_inflight_pulls
            or self._inflight[tenant] >= self._settings.max_inflight_pulls_per_tenant
        ):
            await respond(send, 503, {"error": "inflight-exceeded", "retryable": True})
            return
        self._inflight[tenant] += 1
        try:
            answer = await self._handler.handle(request)
        finally:
            self._inflight[tenant] -= 1
            if not self._inflight[tenant]:
                del self._inflight[tenant]
        if answer.body is None:
            await send(
                {
                    "type": "http.response.start",
                    "status": answer.status_code,
                    "headers": [],
                }
            )
            await send({"type": "http.response.body", "body": b""})
            return
        await respond(send, answer.status_code, answer.body)


def create_app(
    dependencies: ModelResolvedDependencies,
    *,
    settings: ModelBatchPullSettings | None = None,
    caller_rules: ModelBatchIngestOverlay | None = None,
    claims: ProtocolTenantClaims | None = None,
    environ: dict[str, str] | None = None,
) -> BatchPullApp | UnconfiguredApp:
    """The factory the contract's `http_mount` names; the runtime passes the dependencies its container resolved.

    A runtime where the batch ingest door has no record has no way to judge a caller: it boots, and this mount answers
    503 not-configured, as that door does.
    """
    reader = cast(
        "ProtocolBusRecordReader", dependencies.get(ProtocolBusRecordReader.__name__)
    )
    try:
        rules = caller_rules or load_caller_rules(environ)
    except NodeOverlayNotFoundError:
        return UnconfiguredApp()
    loaded = settings or load_settings(environ)
    return BatchPullApp(
        settings=loaded,
        caller_rules=rules,
        claims=claims or claims_for(rules.claims),
        handler=HandlerGatewayBatchPull(
            settings=loaded,
            bindings=OverlayBindings(rules),
            reader=reader,
            runtimes=SessionRuntimeDirectory(
                reader,
                topic=loaded.session_topic,
                window_s=loaded.attached_window_s,
            ),
        ),
        path_prefix=mount_prefix(),
    )


__all__ = ["BatchPullApp", "create_app", "mount_prefix", "read_query"]
