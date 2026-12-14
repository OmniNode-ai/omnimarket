# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Google error-body signals read by the provider quota policy.

Moved out of ``omnimarket.inference.provider_quota_policy`` (OMN-26620).
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Any

from omnimarket.handlers.handler_provider_quota_reset import parse_retry_delay


def google_details(body: dict[str, Any] | None) -> list[dict[str, Any]]:
    """The ``error.details`` entries of a Google error body (google.rpc types)."""
    error = body.get("error") if isinstance(body, dict) else None
    details = error.get("details") if isinstance(error, dict) else None
    if not isinstance(details, list):
        return []
    return [d for d in details if isinstance(d, dict)]


def google_quota_ids(body: dict[str, Any] | None) -> list[str]:
    """Every ``QuotaFailure`` violation's ``quotaId`` (e.g. ...PerMinute...)."""
    ids: list[str] = []
    for detail in google_details(body):
        if not str(detail.get("@type", "")).endswith("google.rpc.QuotaFailure"):
            continue
        for violation in detail.get("violations") or []:
            if isinstance(violation, dict) and isinstance(
                violation.get("quotaId"), str
            ):
                ids.append(violation["quotaId"])
    return ids


def google_retry_info(
    body: dict[str, Any] | None, *, reference: datetime
) -> datetime | None:
    """``RetryInfo.retryDelay`` ("37s", "8.33s") as an absolute instant."""
    for detail in google_details(body):
        if not str(detail.get("@type", "")).endswith("google.rpc.RetryInfo"):
            continue
        match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)s\s*", str(detail.get("retryDelay")))
        if match:
            return reference + timedelta(seconds=float(match.group(1)))
    return None


#: OMN-26620 Amendment 23, item 2 (AC117, fixer f7): a numeric 429 /
#: RESOURCE_EXHAUSTED that is not a daily quota cools down this long when the
#: provider states no delay (Retry-After, RetryInfo or the message).
PER_MINUTE_FALLBACK_SECONDS = 60


def google_per_minute_cooldown(
    retry_after: datetime | None,
    body: dict[str, Any] | None,
    message: str,
    *,
    reference: datetime,
) -> tuple[datetime, str]:
    """When a non-daily Google 429 may be retried, and where that came from.

    Order: the ``Retry-After`` instant, ``RetryInfo.retryDelay``, the message's
    "retry in Ns", then the per-minute fallback.
    """
    if retry_after is not None:
        return retry_after, "Retry-After header"
    disabled_until = google_retry_info(body, reference=reference)
    if disabled_until is not None:
        return disabled_until, "RetryInfo.retryDelay"
    disabled_until = parse_retry_delay(message, reference=reference)
    if disabled_until is not None:
        return disabled_until, "provider-stated retry delay"
    return (
        reference + timedelta(seconds=PER_MINUTE_FALLBACK_SECONDS),
        f"per-minute fallback of {PER_MINUTE_FALLBACK_SECONDS}s",
    )
