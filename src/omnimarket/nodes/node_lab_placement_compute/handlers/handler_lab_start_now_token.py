# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Handler of node_lab_start_now_token."""

from __future__ import annotations

from omnimarket.models.model_lab_start_now_token import (
    ModelNodeLabStartNowTokenRequest,
    ModelNodeLabStartNowTokenResult,
)


class HandlerNodeLabStartNowToken:
    """Handler of the node."""

    def handle(
        self,
        request: ModelNodeLabStartNowTokenRequest,
    ) -> ModelNodeLabStartNowTokenResult:
        token_value = token(
            wait_asked=request.wait_asked,
            host_tools=request.host_tools,
        )
        return ModelNodeLabStartNowTokenResult(
            token=token_value,
        )


def token(
    wait_asked: int | None,
    host_tools: tuple[str, ...],
) -> str | None:
    """The host process token to send with the unit, or None to send without one. None when wait_asked is None or not above zero. Otherwise the text after the prefix "start-now:" of the first word of host_tools that starts with that prefix; None when no word of host_tools starts with it, or when that text is the empty string."""
    if wait_asked is None or wait_asked <= 0:
        return None
    for word in host_tools:
        if word.startswith("start-now:"):
            result = word[len("start-now:") :]
            if result == "":
                return None
            return result
    return None
