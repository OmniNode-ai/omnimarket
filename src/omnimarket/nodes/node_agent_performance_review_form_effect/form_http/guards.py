# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Enforce the local origin and bound the body before the review form handles it."""

import asyncio
from ipaddress import ip_address
from urllib.parse import urlsplit

from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from omnimarket.models.agent_performance_review.model_agent_performance_review_form import (
    ModelAgentPerformanceReviewFormAddress,
    ModelAgentPerformanceReviewFormOverlay,
)


class LocalReviewGuards:
    def __init__(
        self,
        app: ASGIApp,
        *,
        address: ModelAgentPerformanceReviewFormAddress,
        settings: ModelAgentPerformanceReviewFormOverlay,
        csp: str,
    ) -> None:
        self.app = app
        self.origin = address.base_url
        self.authority = urlsplit(self.origin).netloc
        self.read_timeout = settings.read_timeout_s
        self.limit = settings.max_body_bytes
        self.headers = {
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
            "Content-Security-Policy": csp,
        }

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message).update(self.headers)
            await send(message)

        async def reject(status: int, detail: str) -> None:
            await JSONResponse({"error": detail}, status_code=status)(
                scope, receive, send_with_headers
            )

        client = scope.get("client")
        try:
            local = client is not None and ip_address(client[0]).is_loopback
        except ValueError:
            local = False
        headers = Headers(scope=scope)
        origins = headers.getlist("origin")
        post = scope["method"] == "POST"
        if (
            not local
            or headers.getlist("host") != [self.authority]
            or ((post or origins) and origins != [self.origin])
        ):
            await reject(403, "A local review page is required.")
            return
        if not post:
            await self.app(scope, receive, send_with_headers)
            return

        media = headers.getlist("content-type")
        if (
            len(media) != 1
            or media[0].partition(";")[0].strip().lower() != "application/json"
        ):
            await reject(415, "A JSON submission is required.")
            return
        lengths = headers.getlist("content-length")
        if lengths:
            try:
                if (
                    len(lengths) != 1
                    or not lengths[0].isascii()
                    or not lengths[0].isdecimal()
                ):
                    raise ValueError
                size = int(lengths[0])
            except ValueError:
                await reject(400, "Invalid content length.")
                return
            if size > self.limit:
                await reject(413, "The submission is too large.")
                return

        body = bytearray()
        try:
            async with asyncio.timeout(self.read_timeout):
                while True:
                    message = await receive()
                    if message["type"] == "http.disconnect":
                        return
                    chunk = message.get("body", b"")
                    if len(body) + len(chunk) > self.limit:
                        await reject(413, "The submission is too large.")
                        return
                    body.extend(chunk)
                    if not message.get("more_body", False):
                        break
        except TimeoutError:
            await reject(408, "The submission timed out.")
            return

        buffered: Message | None = {
            "type": "http.request",
            "body": bytes(body),
            "more_body": False,
        }

        async def receive_body() -> Message:
            nonlocal buffered
            if buffered is None:
                return await receive()
            ready, buffered = buffered, None
            return ready

        await self.app(scope, receive_body, send_with_headers)
