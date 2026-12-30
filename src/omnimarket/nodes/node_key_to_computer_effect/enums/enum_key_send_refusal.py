# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Why a request to send a key to one computer was refused (OMN-28737)."""

from __future__ import annotations

from enum import StrEnum


class EnumKeySendRefusal(StrEnum):
    """The codes that onex and the web page read. The table with the sentences is in the HTTP handler."""

    NEEDS_SIGN_IN = "KEY_SEND_NEEDS_SIGN_IN"
    NEEDS_CLOUD_KEY = "KEY_SEND_NEEDS_CLOUD_KEY"
    SIGN_IN_AGAIN = "KEY_SEND_SIGN_IN_AGAIN"
    NOT_FOUND = "KEY_SEND_NOT_FOUND"
    NOT_YOUR_KEY = "KEY_SEND_NOT_YOUR_KEY"
    NO_PERSON = "KEY_SEND_NO_PERSON"
    WRONG_CODE = "KEY_SEND_WRONG_CODE"
    CLOSED = "KEY_SEND_CLOSED"
    DENIED = "KEY_SEND_DENIED"
    EXPIRED = "KEY_SEND_EXPIRED"
    ANSWERED = "KEY_SEND_ANSWERED"
    USED = "KEY_SEND_USED"
    KEY_CHANGED = "KEY_SEND_KEY_CHANGED"
    NO_KEY = "KEY_SEND_NO_KEY"
    NOT_ALLOWED = "KEY_SEND_NOT_ALLOWED"
    WRONG_FORM = "KEY_SEND_WRONG_FORM"
    TOO_MANY = "KEY_SEND_TOO_MANY"
    UNAVAILABLE = "KEY_SEND_UNAVAILABLE"
