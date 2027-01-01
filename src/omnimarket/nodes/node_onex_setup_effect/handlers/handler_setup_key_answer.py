# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the cloud answered to a provider key that `onex secret register-tenant-key` sent
(OMN-27629 AC16)."""

from __future__ import annotations

from typing import Any, Final

import httpx

from omnimarket.handlers.routing.gateway_tenant_key_client import (
    GatewayKeyRegistrationError,
)

__all__ = ["HandlerSetupKeyAnswer"]

#: No connection was made, so the key did not leave this computer.
_NEVER_SENT: Final = (
    httpx.ConnectError,
    httpx.ConnectTimeout,
    httpx.PoolTimeout,
    httpx.ProxyError,
    httpx.UnsupportedProtocol,
)
#: The server, or one in front of it, broke off: without a reason, nobody knows how far
#: the key got.
_BROKE_OFF: Final = (500, 502, 504)
_LOST: Final = (
    "the gateway did not answer, so the key may or may not be saved. Look at Provider "
    "API Keys on the web before you run this again."
)
#: The cloud stores a key first and records it after that. It answers 503 when either
#: step fails, in the same words, so its words do not say whether the key is stored.
_UNFINISHED: Final = (
    "the gateway could not finish saving the key, so it may or may not be saved. Look "
    "at Provider API Keys on the web before you run this again."
)


class HandlerSetupKeyAnswer:
    """The stored key's view, which holds no key, or a refusal in the server's words. An
    answer that was lost after the key went out is neither, and so is a 503: the key may
    be stored."""

    def handle(
        self, answer: httpx.Response | httpx.HTTPError, origin: str, value: str
    ) -> dict[str, Any]:
        """``answer`` is what came back from ``origin``, or why nothing did. ``value``,
        the key, is taken out of every refusal."""
        if isinstance(answer, httpx.HTTPError):
            if not isinstance(answer, _NEVER_SENT):
                raise GatewayKeyRegistrationError(_LOST) from answer
            raise GatewayKeyRegistrationError(
                f"the gateway could not be reached ({type(answer).__name__}); "
                "nothing was stored."
            ) from answer
        if answer.is_success:
            view = _json(answer)
            if answer.status_code == 201 and isinstance(view, dict):
                return view
            raise GatewayKeyRegistrationError(_LOST)
        if answer.status_code == 503:
            raise GatewayKeyRegistrationError(_UNFINISHED)
        reason = _reason(answer).replace(value, "[key]")
        if not reason:
            if answer.status_code in _BROKE_OFF:
                raise GatewayKeyRegistrationError(_LOST)
            reason = f"HTTP {answer.status_code}"
        if answer.status_code == 401:
            reason = (
                f"the gateway at {origin} did not accept this sign-in. A key is valid "
                "only at the gateway that minted it; run 'onex cloud login "
                "--base-url <the origin that minted the key>' again"
            )
        raise GatewayKeyRegistrationError(
            f"the gateway refused the key: {reason}. Nothing was stored."
        )


def _json(answer: httpx.Response) -> object:
    """What ``answer`` holds, or None when it is no JSON."""
    try:
        return answer.json()
    except ValueError:
        return None


def _reason(answer: httpx.Response) -> str:
    """The server's own words: a text, the message of a typed refusal, or the first
    entry of its check of the fields; empty without any of them."""
    body = _json(answer)
    said = body.get("detail") if isinstance(body, dict) else None
    if isinstance(said, list) and said:
        said = said[0]
    if isinstance(said, dict):
        said = said.get("message", said.get("msg"))
    text = said.strip() if isinstance(said, str) else ""
    return text.removeprefix("Value error, ").removesuffix(".")
