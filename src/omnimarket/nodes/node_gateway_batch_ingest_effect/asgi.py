# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The mounted ASGI app: a thin adapter from HTTP to the handler. It owns no business rule.

Order of refusal, each before any later work: method and path, header limits (431), content-length (400, 413), the
in-flight reservation (503), the bearer token (401), then the bounded body read (408, 413), the JSON read (422, 400) and
the handler. The reservation is released in a finally on every exit.

The bounds follow the settings store while the door serves: a request starts one read of the record in the background when
none is running, and bounds that changed apply from a later request on. A request keeps the bounds it began with, and waits
for no read. A record that cannot be read or honoured leaves the bounds as they are. Everything else of the record (claims,
topics, tenants, kafka) is read when the door starts.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from collections.abc import Awaitable, Callable, MutableMapping
from pathlib import Path
from typing import Any

import yaml

from omnimarket.handlers.overlay_store.overlay_errors import NodeOverlayNotFoundError
from omnimarket.nodes.node_gateway_batch_ingest_effect.claims_issuer_jwks import (
    IssuerJwksClaims,
    IssuerSelectedClaims,
)
from omnimarket.nodes.node_gateway_batch_ingest_effect.claims_jwks import LabJwksClaims
from omnimarket.nodes.node_gateway_batch_ingest_effect.handlers.handler_gateway_batch_ingest import (
    HandlerGatewayBatchIngest,
)
from omnimarket.nodes.node_gateway_batch_ingest_effect.ingress import (
    InflightGate,
    IngressRefusedError,
    bearer_token,
    check_headers,
    declared_length,
    reservation_bytes,
)
from omnimarket.nodes.node_gateway_batch_ingest_effect.json_guard import (
    JsonRefusedError,
    parse_json,
)
from omnimarket.nodes.node_gateway_batch_ingest_effect.kafka_publisher import (
    KafkaConfirmingPublisher,
)
from omnimarket.nodes.node_gateway_batch_ingest_effect.models.model_batch_ingest import (
    ModelBatchIngestRequest,
    ModelTenantBinding,
)
from omnimarket.nodes.node_gateway_batch_ingest_effect.overlay import (
    ModelBatchIngestOverlay,
    ModelClaimsOverlay,
    ModelIssuerClaimsOverlay,
    load_overlay,
    record_reader,
)
from omnimarket.nodes.node_gateway_batch_ingest_effect.protocols.protocol_record_publisher import (
    ProtocolRecordPublisher,
)
from omnimarket.nodes.node_gateway_batch_ingest_effect.protocols.protocol_tenant_bindings import (
    ProtocolTenantBindings,
)
from omnimarket.nodes.node_gateway_batch_ingest_effect.protocols.protocol_tenant_claims import (
    ClaimsRefusedError,
    ProtocolTenantClaims,
)

_Scope = MutableMapping[str, Any]
_Message = MutableMapping[str, Any]
_Receive = Callable[[], Awaitable[_Message]]
_Send = Callable[[_Message], Awaitable[None]]

_ReadRecord = Callable[[], Awaitable[ModelBatchIngestOverlay | None]]

CONTRACT_PATH = Path(__file__).with_name("contract.yaml")

logger = logging.getLogger(__name__)


def mount_ceiling() -> tuple[str, int]:
    """The contract's mount path prefix and the body ceiling the runtime enforces on it."""
    mount = yaml.safe_load(CONTRACT_PATH.read_text(encoding="utf-8"))["http_mount"]
    return str(mount["path_prefix"]), int(mount["max_body_bytes"])


def refuse_beyond_mount(overlay: ModelBatchIngestOverlay, ceiling: int) -> None:
    """The mount enforces its own ceiling, so bounds that do not fit it are refused."""
    if overlay.limits.max_body_bytes > ceiling:
        raise ValueError(
            "overlay max_body_bytes exceeds the contract's http_mount max_body_bytes"
        )
    if overlay.limits.chunk_headroom_bytes <= ceiling:
        raise ValueError(
            "chunk_headroom_bytes must exceed the mount's max_body_bytes so no server chunk can pass its reservation"
        )


class OverlayBindings:
    """The tenant registry the overlay declares."""

    def __init__(self, overlay: ModelBatchIngestOverlay) -> None:
        self._by_id = {t.tenant_id: t for t in overlay.tenants}
        self._by_slug = {t.tenant_slug: t for t in overlay.tenants}

    def binding_for(self, tenant_id: str) -> ModelTenantBinding | None:
        return self._by_id.get(tenant_id)

    def holder_of_slug(self, tenant_slug: str) -> ModelTenantBinding | None:
        return self._by_slug.get(tenant_slug)


class BatchIngestApp:
    """One ASGI application; its mutable state is the in-flight counters and the bounds the settings store holds."""

    def __init__(
        self,
        *,
        overlay: ModelBatchIngestOverlay,
        claims: ProtocolTenantClaims,
        bindings: ProtocolTenantBindings,
        publisher: ProtocolRecordPublisher | None,
        path_prefix: str,
        mount_max_body_bytes: int,
        read_record: _ReadRecord | None = None,
    ) -> None:
        refuse_beyond_mount(overlay, mount_max_body_bytes)
        self._mount_max_body_bytes = mount_max_body_bytes
        self._read_record = read_record
        self._reading: asyncio.Task[None] | None = None
        self._overlay = overlay
        self._claims = claims
        self._bindings = bindings
        self._publisher = publisher
        self._path_prefix = path_prefix
        self._gate = InflightGate(
            overlay.limits.max_inflight_requests, overlay.limits.max_inflight_bytes
        )
        self._handler: HandlerGatewayBatchIngest | None = None
        if publisher is not None:
            self._handle_with(publisher)

    @property
    def gate(self) -> InflightGate:
        return self._gate

    def _handle_with(self, publisher: ProtocolRecordPublisher) -> None:
        """Serve the overlay the door holds now."""
        self._handler = HandlerGatewayBatchIngest(
            overlay=self._overlay, bindings=self._bindings, publisher=publisher
        )

    def _follow_limits(self) -> None:
        """Start one background read of the record's bounds, when none is running."""
        if self._read_record is not None and (
            self._reading is None or self._reading.done()
        ):
            self._reading = asyncio.create_task(self._take_limits(self._read_record))

    async def _take_limits(self, read_record: _ReadRecord) -> None:
        try:
            # A store that never answers must not hold the one read; the upload deadline is the longest the door waits for anything.
            async with asyncio.timeout(self._overlay.limits.total_upload_deadline_s):
                held = await read_record()
            if held is None or held.limits == self._overlay.limits:
                return
            taken = ModelBatchIngestOverlay.model_validate(
                {**self._overlay.model_dump(), "limits": held.limits.model_dump()}
            )
            refuse_beyond_mount(taken, self._mount_max_body_bytes)
        except Exception as exc:
            # The door serves on with the bounds it has. The class alone is logged: a record's values are not for a log.
            logger.warning(
                "batch ingest door: the stored bounds were not taken: %s",
                type(exc).__name__,
            )
            return
        before, self._overlay = self._overlay.limits, taken
        self._gate.resize(
            taken.limits.max_inflight_requests, taken.limits.max_inflight_bytes
        )
        if self._publisher is not None:
            self._handle_with(self._publisher)
        logger.info(
            "batch ingest door: bounds taken from the settings store: max_body_bytes %d -> %d",
            before.max_body_bytes,
            taken.limits.max_body_bytes,
        )

    async def __call__(self, scope: _Scope, receive: _Receive, send: _Send) -> None:
        if scope["type"] == "lifespan":
            await self._lifespan(receive, send)
        elif scope["type"] == "http":
            await self._http(scope, receive, send)

    async def _lifespan(self, receive: _Receive, send: _Send) -> None:
        while True:
            message = await receive()
            if message["type"] == "lifespan.startup":
                try:
                    if self._publisher is None:
                        self._publisher = KafkaConfirmingPublisher.from_overlay(
                            self._overlay, os.environ
                        )
                    self._handle_with(self._publisher)
                except Exception as exc:
                    await send(
                        {
                            "type": "lifespan.startup.failed",
                            "message": f"{type(exc).__name__}: {exc}",
                        }
                    )
                    return
                await send({"type": "lifespan.startup.complete"})
            elif message["type"] == "lifespan.shutdown":
                if self._reading is not None:
                    self._reading.cancel()
                close = getattr(self._publisher, "close", None)
                if callable(close):
                    close()
                await send({"type": "lifespan.shutdown.complete"})
                return

    @staticmethod
    async def respond(
        send: _Send, status: int, body: dict[str, object], *, close: bool = False
    ) -> None:
        payload = json.dumps(body, separators=(",", ":")).encode("utf-8")
        headers = [
            (b"content-type", b"application/json"),
            (b"content-length", str(len(payload)).encode()),
        ]
        if close:
            headers.append((b"connection", b"close"))
        await send(
            {"type": "http.response.start", "status": status, "headers": headers}
        )
        await send({"type": "http.response.body", "body": payload})

    async def _http(self, scope: _Scope, receive: _Receive, send: _Send) -> None:
        if scope["path"] != self._path_prefix:
            await self.respond(send, 404, {"error": "not-found"})
            return
        if scope["method"] != "POST":
            await self.respond(send, 405, {"error": "method-not-allowed"})
            return
        # One request, one set of bounds: a change taken while it is served applies to the requests after it.
        overlay, handler = self._overlay, self._handler
        if handler is None:
            await self.respond(send, 503, {"error": "starting", "retryable": True})
            return
        self._follow_limits()
        reserved = 0
        try:
            headers = check_headers(list(scope["headers"]), overlay)
            declared = declared_length(headers, overlay)
            reserved = reservation_bytes(declared, overlay)
            if not self._gate.try_reserve(reserved):
                reserved = 0
                await self.respond(
                    send, 503, {"error": "inflight-exceeded", "retryable": True}
                )
                return
            token = bearer_token(headers)
            try:
                verified = await asyncio.to_thread(self._claims.verify, token)
            except ClaimsRefusedError as exc:
                await self.respond(send, 401, {"error": exc.reason})
                return
            body = await self._read_body(receive, declared, overlay)
            try:
                document = parse_json(body, max_depth=overlay.limits.max_json_depth)
            except JsonRefusedError as exc:
                await self.respond(
                    send,
                    422 if exc.reason == "json-too-deep" else 400,
                    {"error": exc.reason},
                )
                return
            response = await handler.handle(
                ModelBatchIngestRequest(claims=verified, document=document)
            )
            await self.respond(send, response.status_code, response.body)
        except IngressRefusedError as exc:
            await self.respond(
                send, exc.status, {"error": exc.reason}, close=exc.status in (408, 413)
            )
        finally:
            if reserved:
                self._gate.release(reserved)

    async def _read_body(
        self, receive: _Receive, declared: int | None, overlay: ModelBatchIngestOverlay
    ) -> bytes:
        """Read at most the bound plus one chunk, under an idle timeout and a total upload deadline."""
        lim = overlay.limits
        bound = lim.max_body_bytes if declared is None else declared
        loop = asyncio.get_running_loop()
        deadline = loop.time() + lim.total_upload_deadline_s
        body = bytearray()
        while True:
            remaining = deadline - loop.time()
            if remaining <= 0:
                raise IngressRefusedError(408, "body-timeout")
            try:
                message = await asyncio.wait_for(
                    receive(), min(lim.read_idle_timeout_s, remaining)
                )
            except TimeoutError:
                raise IngressRefusedError(408, "body-timeout") from None
            if message["type"] == "http.disconnect":
                raise IngressRefusedError(400, "client-disconnected")
            body.extend(message.get("body", b""))
            if len(body) > bound:
                raise IngressRefusedError(413, "body-too-large")
            if not message.get("more_body", False):
                return bytes(body)


class UnconfiguredApp:
    """Mounted when no overlay is configured: the runtime boots, and the door answers 503 until one is."""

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
            await BatchIngestApp.respond(
                send, 503, {"error": "not-configured", "retryable": True}
            )


def claims_for(
    config: ModelClaimsOverlay | ModelIssuerClaimsOverlay,
) -> ProtocolTenantClaims:
    """The verifier the overlay names: the lab key set, or the sign-in issuer's own."""
    if isinstance(config, ModelIssuerClaimsOverlay):
        return IssuerJwksClaims(config)
    return LabJwksClaims(config)


def door_claims(overlay: ModelBatchIngestOverlay) -> ProtocolTenantClaims:
    """The one verifier both gateway doors judge a caller with, built from the record they share."""
    first = claims_for(overlay.claims)
    if overlay.sign_in_claims is None:
        return first
    return IssuerSelectedClaims(
        {
            overlay.claims.issuer: first,
            overlay.sign_in_claims.issuer: claims_for(overlay.sign_in_claims),
        }
    )


def create_app(
    *,
    overlay: ModelBatchIngestOverlay | None = None,
    claims: ProtocolTenantClaims | None = None,
    bindings: ProtocolTenantBindings | None = None,
    publisher: ProtocolRecordPublisher | None = None,
    environ: dict[str, str] | None = None,
) -> BatchIngestApp | UnconfiguredApp:
    """The factory the contract's `http_mount` names; with no arguments everything comes from the overlay.

    A runtime with no overlay for this node (a sandbox that does not serve the door) still boots: the mount answers 503
    not-configured instead of failing the runtime's startup. A broken overlay still refuses.
    """
    try:
        loaded = overlay or load_overlay(environ)
    except NodeOverlayNotFoundError:
        return UnconfiguredApp()
    prefix, ceiling = mount_ceiling()
    return BatchIngestApp(
        overlay=loaded,
        claims=claims or door_claims(loaded),
        bindings=bindings or OverlayBindings(loaded),
        publisher=publisher,
        path_prefix=prefix,
        mount_max_body_bytes=ceiling,
        # A door handed its overlay is not the store's; one that read the store follows it.
        read_record=None if overlay is not None else record_reader(environ),
    )


__all__ = [
    "BatchIngestApp",
    "OverlayBindings",
    "UnconfiguredApp",
    "create_app",
    "door_claims",
    "mount_ceiling",
]
