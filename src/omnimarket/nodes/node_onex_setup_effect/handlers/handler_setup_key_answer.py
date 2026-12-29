# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the cloud answered to a provider key that `onex secret register-tenant-key` sent
(OMN-27629 AC16)."""

from __future__ import annotations

from typing import Any

import httpx

from omnimarket.handlers.routing.gateway_tenant_key_client import (
    GatewayKeyRegistrationError,
)

__all__ = ["HandlerSetupKeyAnswer"]


class HandlerSetupKeyAnswer:
    """The stored key's view, which holds no key, or a refusal in the server's words."""

    def handle(
        self, answer: httpx.Response | httpx.HTTPError, origin: str, value: str
    ) -> dict[str, Any]:
        """``answer`` is what came back from ``origin``, or why nothing did. ``value``,
        the key, is taken out of every refusal."""
        if isinstance(answer, httpx.HTTPError):
            raise GatewayKeyRegistrationError(
                f"the gateway could not be reached ({type(answer).__name__}); "
                "nothing was stored."
            ) from answer
        if answer.status_code == 201:
            view = answer.json()
            if isinstance(view, dict):
                return view
            raise GatewayKeyRegistrationError("the gateway answered an unreadable view")
        reason = _reason(answer).replace(value, "[key]")
        if answer.status_code == 401:
            reason = (
                f"the gateway at {origin} did not accept this sign-in. A key is valid "
                "only at the gateway that minted it; run 'onex cloud login "
                "--base-url <the origin that minted the key>' again"
            )
        raise GatewayKeyRegistrationError(
            f"the gateway refused the key: {reason}. Nothing was stored."
        )


def _reason(answer: httpx.Response) -> str:
    """The server's own words: a text, the message of a typed refusal, or the first
    entry of its check of the fields; without any of them, the status."""
    try:
        said = answer.json()["detail"]
    except (ValueError, KeyError, TypeError):
        said = None
    if isinstance(said, list) and said:
        said = said[0]
    if isinstance(said, dict):
        said = said.get("message", said.get("msg"))
    text = said.strip() if isinstance(said, str) else ""
    text = text.removeprefix("Value error, ").removesuffix(".")
    return text or f"HTTP {answer.status_code}"
