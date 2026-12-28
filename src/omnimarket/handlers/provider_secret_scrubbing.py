# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Credential scrubbing for provider error text.

Moved out of ``omnimarket.inference.provider_response_error`` unchanged (OMN-26620).
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import Any

from omnimarket.handlers.prompt_screening.key_shapes import KEY_SHAPES

#: Shapes of a credential that must never survive into a message, even though a
#: provider's own error text is not expected to echo one.
_KEY_VALUES: re.Pattern[str] = re.compile(
    r"AIza[0-9A-Za-z_\-]{20,}|sk-[A-Za-z0-9_\-]{16,}|"
    # OMN-26620 Amendment 23, item 10: the other providers' key shapes. Google's
    # newer "AQ." keys, Hopscotch ub_live_, Z.AI's "<32 hex id>.<secret>",
    # Fireworks fw_, Hugging Face hf_ and NVIDIA nvapi-.
    # Item 5 (fixer f7): an AQ. body may carry an inner "." and be short; the
    # 12-character floor and the word-start guard keep "FAQ.html" or "AQ.short".
    r"(?<![A-Za-z0-9])AQ\.(?=[A-Za-z0-9_.\-]{12,})[A-Za-z0-9_\-]+"
    r"(?:\.[A-Za-z0-9_\-]+)*|ub_live_[A-Za-z0-9_\-]{8,}|"
    r"\b[0-9a-f]{32}\.[A-Za-z0-9]{8,}|fw_[A-Za-z0-9]{12,}|hf_[A-Za-z0-9]{16,}|"
    r"nvapi-[A-Za-z0-9_\-]{16,}"
)
_SECRET_SHAPES: re.Pattern[str] = re.compile(
    _KEY_VALUES.pattern
    + r"|(?i:bearer)\s+[A-Za-z0-9._\-]{8,}|(?i:(?:api_?key|key)=)[^&\s\"']+"
)

#: OMN-26620 Amendment 23 item 3: a provider's own masked copy of a key ("sk-proj-...WxYz",
#: "fw_Q7a****9Zk2") is still part of the key. A known key prefix, then a mask.
_MASK_JOIN = r"(?:\.{2,}|\u2026|\*+)"
_MASKED_SHAPES: re.Pattern[str] = re.compile(
    r"(?<![A-Za-z0-9])(?:sk-|fw_|hf_|AQ\.|AIza|nvapi-|ub_live_)[A-Za-z0-9_\-]{0,48}"
    + _MASK_JOIN
    + r"[A-Za-z0-9_\-]{0,12}"
)
_MASK_TAIL = r"[A-Za-z0-9_\-]{0,48}"


def _masked_forms_of(secret: str) -> re.Pattern[str]:
    """The stored key's own first four or last four characters, joined by a mask."""
    head, tail = re.escape(secret[:4]), re.escape(secret[-4:])
    return re.compile(
        rf"(?<![A-Za-z0-9]){head}{_MASK_TAIL}{_MASK_JOIN}[A-Za-z0-9_\-]{{0,12}}"
        rf"|[A-Za-z0-9_\-]{{0,12}}{_MASK_JOIN}{_MASK_TAIL}{tail}(?![A-Za-z0-9])"
    )


#: A stored key shorter than this is not cut out of text: a 3-letter "key" would
#: eat ordinary words. No real provider key is this short.
_MIN_EXACT_SECRET_CHARS = 8

#: The request headers a provider takes its key in (Authorization: Bearer for
#: OpenAI-compatible rows, x-api-key for Anthropic, x-goog-api-key for Google).
_KEY_HEADERS: frozenset[str] = frozenset(
    {"authorization", "x-api-key", "x-goog-api-key", "api-key"}
)


def secrets_from_headers(headers: Mapping[str, Any] | None) -> tuple[str, ...]:
    """The key values a request's headers carry, for :func:`scrub_secrets`.

    Reads ``Authorization`` (without its ``Bearer`` word), ``x-api-key``,
    ``x-goog-api-key`` and ``api-key``. Never logs or returns anything else.
    """
    found: list[str] = []
    for name, value in (headers or {}).items():
        if str(name).lower() not in _KEY_HEADERS or not isinstance(value, str):
            continue
        key = re.sub(r"^\s*bearer\s+", "", value, flags=re.IGNORECASE).strip()
        if len(key) >= _MIN_EXACT_SECRET_CHARS:
            found.append(key)
    return tuple(found)


def scrub_secrets(text: str, secrets: tuple[str, ...] = ()) -> str:
    """Replace the stored keys' own values, then anything shaped like one.

    ``secrets`` are the key values this call was made with: a provider that
    echoes the key back is scrubbed whatever shape the key has (OMN-26620
    Amendment 23, item 10).
    """
    for secret in sorted({s.strip() for s in secrets if s}, key=len, reverse=True):
        if len(secret) >= _MIN_EXACT_SECRET_CHARS:
            text = text.replace(secret, "[redacted]")
            text = _masked_forms_of(secret).sub("[redacted]", text)
    text = _MASKED_SHAPES.sub("[redacted]", text)
    # The shapes the prompt check knows come last: they would take a name glued to a key along.
    return KEY_SHAPES.sub("[redacted]", _SECRET_SHAPES.sub("[redacted]", text))


def scrub_key_values(text: str) -> str:
    """Replace what is shaped like a provider's key, and nothing that only names one:
    ``api_key=os.environ[...]`` in a person's own text stays (OMN-26620 AC233)."""
    return KEY_SHAPES.sub("[redacted]", _KEY_VALUES.sub("[redacted]", text))


#: Bound on the provider text a message carries, so a large HTML error page
#: cannot swamp a receipt.
_MAX_PROVIDER_TEXT_CHARS = 1000


def provider_message_from_text(
    text: str | None, secrets: tuple[str, ...] = ()
) -> str | None:
    """The provider's own error sentence out of a raw error body, or ``None``.

    Reads the OpenAI shape (``{"error": {"message": ...}}``), Google's
    OpenAI-compatible shape (the same object wrapped in a one-element list) and a
    bare ``{"message": ...}``. A body that is not JSON is returned stripped and
    bounded, since that text is still what the provider said. Credential shapes
    are scrubbed either way.
    """
    if not text or not text.strip():
        return None
    raw = text.strip()
    try:
        body: Any = json.loads(raw)
    except ValueError:
        return scrub_secrets(raw[:_MAX_PROVIDER_TEXT_CHARS], secrets)
    if isinstance(body, list) and body:
        body = body[0]
    if isinstance(body, Mapping):
        error = body.get("error")
        if isinstance(error, Mapping) and isinstance(error.get("message"), str):
            message = error["message"].strip()
        elif isinstance(body.get("message"), str):
            message = body["message"].strip()
        else:
            message = ""
        if message:
            return scrub_secrets(message[:_MAX_PROVIDER_TEXT_CHARS], secrets)
    return scrub_secrets(raw[:_MAX_PROVIDER_TEXT_CHARS], secrets)
