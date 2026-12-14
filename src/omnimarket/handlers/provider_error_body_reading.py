# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Reading a provider error body and its Retry-After header.

Moved out of ``omnimarket.inference.provider_quota_policy`` (OMN-26620).
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from typing import Any


def extract_error_status(body: dict[str, Any] | None) -> str | None:
    """The provider's symbolic status (Google ``RESOURCE_EXHAUSTED``), if any."""
    if not isinstance(body, dict):
        return None
    error = body.get("error")
    if not isinstance(error, dict):
        return None
    status = error.get("status")
    return None if status is None else str(status)


def parse_retry_after(
    headers: Mapping[str, str] | None, *, reference: datetime
) -> datetime | None:
    """Read an HTTP ``Retry-After`` header as an absolute instant (OMN-20154).

    Accepts delta-seconds and an HTTP-date, per RFC 9110. Header names are
    matched case-insensitively. Returns ``None`` when absent or unreadable.
    """
    if not headers:
        return None
    value: str | None = None
    for name, raw in headers.items():
        if name.lower() == "retry-after":
            value = str(raw).strip()
            break
    if not value:
        return None
    try:
        seconds = float(value)
    except ValueError:
        seconds = None
    if seconds is not None:
        return reference + timedelta(seconds=seconds) if seconds >= 0 else None
    try:
        parsed = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed


def extract_error_message(body: dict[str, Any] | None) -> str:
    if not isinstance(body, dict):
        return ""
    error = body.get("error")
    if not isinstance(error, dict):
        return ""
    return str(error.get("message") or "")
