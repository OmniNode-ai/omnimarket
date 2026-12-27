# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the delegation gateway's refusal responses say (OMN-18294, OMN-18296)."""

from __future__ import annotations

import httpx


def gateway_detail(response: httpx.Response) -> str:
    """The server's own ``detail``, plus the field-level errors beside it.

    OMN-18294. This read ``detail`` alone, and ``detail`` on a contract
    violation is the deliberately generic "payload does not conform to the
    workflow contract". The specifics were already in the same body: the
    gateway merges an ``errors`` list of ``{field, message}`` next to
    ``detail`` (onex-api ``routers/workflows.py``, via
    ``refusal_codes.error_response``). Dropping it is what turned an
    actionable refusal — "prompt: must be at most 65536 characters" — into
    a sentence a customer could do nothing with. Measured live in dogfood
    round 2 on a 58,368-character prompt.

    Still not the whole body: ``errors`` is a declared, structured field
    with a known shape, not arbitrary server content. Anything malformed
    is skipped rather than rendered, because an exception raised while
    formatting a refusal would replace it with a traceback.
    """
    try:
        body = response.json()
    except ValueError:
        return "(no JSON body)"
    if not isinstance(body, dict):
        return "(no detail field)"

    detail = body.get("detail")
    rendered = detail if isinstance(detail, str) else "(no detail field)"

    errors = body.get("errors")
    if not isinstance(errors, list):
        return rendered
    fields = [
        f"{item['field']}: {item['message']}"
        for item in errors
        if isinstance(item, dict)
        and isinstance(item.get("field"), str)
        and isinstance(item.get("message"), str)
    ]
    if not fields:
        return rendered
    # Every violation at once. Fixing one, resubmitting to discover the
    # next, and repeating is not a workflow a customer should be handed.
    return f"{rendered} ({'; '.join(fields)})"


def retry_after_seconds(response: httpx.Response) -> float | None:
    """Read ``Retry-After`` as a delay in seconds, or report it absent.

    Only the delta-seconds form is read. The HTTP-date form is legal and
    this gateway does not send it; reporting an unread header as absent
    falls back to the loop's own backoff, which is the behaviour the header
    would have produced anyway. A negative or non-numeric value is likewise
    absent -- obeying "come back 5 seconds ago" is not obedience.
    """
    raw = response.headers.get("retry-after")
    if raw is None:
        return None
    try:
        seconds = float(raw.strip())
    except ValueError:
        return None
    return seconds if seconds >= 0.0 else None


def is_rate_window_refusal(response: httpx.Response) -> bool:
    """Whether a 429 is the per-minute request window, which clears by waiting.

    OMN-27346. The gateway's body names ``window: minute`` with the plan's
    ``limit``. A limit of 0 is a blocked tenant, and a body with no window is a
    plan quota: waiting clears neither.
    """
    try:
        body = response.json()
    except ValueError:
        return False
    if not isinstance(body, dict) or body.get("window") != "minute":
        return False
    limit = body.get("limit")
    return isinstance(limit, int) and limit > 0


def is_fenced(response: httpx.Response) -> bool:
    try:
        body = response.json()
    except ValueError:
        return False
    return isinstance(body, dict) and body.get("fenced") is True
