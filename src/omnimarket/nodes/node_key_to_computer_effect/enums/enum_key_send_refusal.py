# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Why a request to send a key to one computer was refused (OMN-28737)."""

from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum
from typing import Final


class EnumKeySendRefusal(StrEnum):
    """The codes that onex and the web page read."""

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


#: What a person reads for each code. onex prints these, never the words of an answer:
#: somebody on its connection could write a false page and a false code into one.
KEY_SEND_SENTENCES: Final[Mapping[EnumKeySendRefusal, str]] = {
    EnumKeySendRefusal.NEEDS_SIGN_IN: "Sign in on the web page to answer.",
    EnumKeySendRefusal.NEEDS_CLOUD_KEY: "Start this in onex.",
    EnumKeySendRefusal.SIGN_IN_AGAIN: "Sign in again, then answer.",
    EnumKeySendRefusal.NOT_FOUND: "This request does not exist.",
    EnumKeySendRefusal.NOT_YOUR_KEY: (
        "Only the person who saved this key can send it to a computer."
    ),
    EnumKeySendRefusal.NO_PERSON: (
        "We do not know who saved this key. Save it again on the web page, "
        "then try again."
    ),
    EnumKeySendRefusal.WRONG_CODE: "This is not the code that onex shows.",
    EnumKeySendRefusal.CLOSED: "Too many wrong codes. Start again in onex.",
    EnumKeySendRefusal.DENIED: "The answer was no. Nothing was sent.",
    EnumKeySendRefusal.EXPIRED: "The 5 minutes are over. Nothing was sent.",
    EnumKeySendRefusal.ANSWERED: "This request already has an answer.",
    EnumKeySendRefusal.USED: "This request is used up. Start again in onex.",
    # Another collect of the same request can have got the key a moment before. So
    # this does not say whether one was sent.
    EnumKeySendRefusal.KEY_CHANGED: "This key was replaced or disconnected.",
    EnumKeySendRefusal.NO_KEY: "There is no saved key for this provider.",
    EnumKeySendRefusal.NOT_ALLOWED: "This key cannot be used in a second place.",
    EnumKeySendRefusal.WRONG_FORM: "This request does not have the right form.",
    EnumKeySendRefusal.TOO_MANY: "Too many requests this hour. Try again later.",
    # Every route gives this code, also after a key was sent. So it does not say
    # whether one was.
    EnumKeySendRefusal.UNAVAILABLE: (
        "This did not work just now. Try again. If it goes on, check on the web "
        "page that the key is still connected."
    ),
}
