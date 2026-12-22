# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The node's only outbound call: a bounded, read-only GET of a dispatch status.

No redirects are followed and no proxy setting is read from the environment.
The caller states the timeout and the response byte cap.
"""

from __future__ import annotations

import httpx


async def read_dispatch_status(
    url: str, *, timeout_seconds: float, max_response_bytes: int
) -> tuple[int, bytes]:
    """Return the status code and raw body of ``url``, refusing an oversized one."""
    headers = {"Accept": "application/json", "Accept-Encoding": "identity"}
    async with (
        httpx.AsyncClient(
            follow_redirects=False, timeout=timeout_seconds, trust_env=False
        ) as client,
        client.stream("GET", url, headers=headers) as response,
    ):
        if response.headers.get("content-encoding", "identity") != "identity":
            raise ValueError("status response is encoded")
        body = bytearray()
        async for chunk in response.aiter_bytes():
            body.extend(chunk)
            if len(body) > max_response_bytes:
                raise ValueError("status response is over the byte cap")
        return response.status_code, bytes(body)
