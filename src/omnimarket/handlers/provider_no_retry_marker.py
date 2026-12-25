# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The provider do-not-retry marker.

Moved out of ``omnimarket.inference.provider_response_error`` unchanged (OMN-26620).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

#: Marker the call path appends when the provider sent ``x-should-retry: false``,
#: so the text-only bus wire carries the provider's instruction to the
#: orchestrator, which then never re-asks the same backend.
NO_RETRY_MARKER = "provider_asked_no_retry"


def provider_said_do_not_retry(headers: Mapping[str, Any] | None) -> bool:
    """Whether the response carried ``x-should-retry: false``.

    Anthropic (platform.claude.com/docs/en/api/errors#retries) and Reflection
    (developers.reflection.ai/errors.md) both say not to retry such a response.
    """
    if not headers:
        return False
    for name, value in headers.items():
        if str(name).lower() == "x-should-retry":
            return str(value).strip().lower() == "false"
    return False


def mark_do_not_retry(message: str) -> str:
    """``message`` with the do-not-retry marker appended once."""
    return message if NO_RETRY_MARKER in message else f"{message} | {NO_RETRY_MARKER}"
