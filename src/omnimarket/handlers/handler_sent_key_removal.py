# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Cuts the keys a call was made with out of what the server answered (OMN-28736).
It also refuses a key with a character that no API key can have (OMN-27629).

The cloud and the user's own computer use it: directly for a whole JSON body, and inside
``scrub_secrets`` for a text, which then loses every known key form too.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from omnimarket.models.delegation.model_sent_key_removal import (
    MASK_JOIN,
    ModelSentKeyRemovalRequest,
    ModelSentKeyRemovalResult,
)

_MASK_TAIL = r"[A-Za-z0-9_\-]{0,48}"


def _masked_forms_of(secret: str) -> re.Pattern[str]:
    """The stored key's own first four or last four characters, joined by a mask."""
    head, tail = re.escape(secret[:4]), re.escape(secret[-4:])
    return re.compile(
        rf"(?<![A-Za-z0-9]){head}{_MASK_TAIL}{MASK_JOIN}[A-Za-z0-9_\-]{{0,12}}"
        rf"|[A-Za-z0-9_\-]{{0,12}}{MASK_JOIN}{_MASK_TAIL}{tail}(?![A-Za-z0-9])"
    )


#: What a person reads for a key that onex does not use. It never repeats the key.
UNUSABLE_KEY = (
    "This key has a line break or another character that no API key can have. onex did "
    "not use it and saved nothing. Copy the key alone, as one line, and run the command "
    "again."
)
_NOT_IN_A_KEY: re.Pattern[str] = re.compile(r"[^\x20-\x7e]")

#: The letter that Python and JSON write for a control character, after a backslash.
_LETTERS = {"\n": "n", "\r": "r", "\t": "t", "\b": "b", "\f": "f"}


def _written_forms_of(secret: str) -> re.Pattern[str]:
    """The key as it is, or as JSON writes it: ``\\/`` or ``\\u002B``, also JSON in JSON.
    A control character, as in a key of two lines, also as Python writes it: ``\\n`` or
    ``\\x0b``. So the HTTP library names it in its error text (OMN-27629).

    JSON in JSON in JSON has at most 8 backslashes before a sign. The run has that length,
    because a run without an end makes a long row of backslashes very slow."""
    return re.compile(
        "".join(
            sign
            if sign.isascii() and sign.isalnum()
            else rf"(?:\\{{0,8}}{re.escape(sign)}|(?i:\\{{1,8}}(?:u{ord(sign):04x}|x{ord(sign):02x})){_letter_of(sign)})"
            for sign in secret
        )
    )


def _letter_of(sign: str) -> str:
    return rf"|\\{{1,8}}{_LETTERS[sign]}" if sign in _LETTERS else ""


class HandlerSentKeyRemoval:
    """Gives back a text or a whole JSON body without the keys that were sent."""

    def handle(self, request: ModelSentKeyRemovalRequest) -> ModelSentKeyRemovalResult:
        """The answer of one typed request, as the node's contract names it."""
        return ModelSentKeyRemovalResult(value=self.cut(request.value, request.secrets))

    def cut(self, value: Any, secrets: tuple[str, ...]) -> Any:
        """Every other word stays as it is, so a rule that reads the words still sees
        the same ones. A number is a text here only when it holds a key. The caller leaves
        out a very short key, which would cut ordinary words."""
        if isinstance(value, Mapping):
            return {
                self.cut(name, secrets): self.cut(inner, secrets)
                for name, inner in value.items()
            }
        if isinstance(value, list):
            return [self.cut(inner, secrets) for inner in value]
        text = str(value)
        for secret in sorted(
            {s.strip() for s in secrets} - {""}, key=len, reverse=True
        ):
            text = _written_forms_of(secret).sub("[redacted]", text)
            text = _masked_forms_of(secret).sub("[redacted]", text)
        return value if text == str(value) else text

    def refuse_unusable(
        self, key: str, error: type[Exception], words: str = UNUSABLE_KEY
    ) -> None:
        """Raise ``error`` for a key with a sign that is not printable ASCII.

        The HTTP library names a header that it refuses, with the key in it, in its
        error text and its log. So such a key is refused before onex stores it or sends
        a task with it. Who reads a key from a person cuts its ends first.
        """
        if _NOT_IN_A_KEY.search(key):
            raise error(words)

    def require_sendable(self, key: str, secret_ref: str | None) -> None:
        """The same for a saved key: an earlier onex could save one.

        A saved key with a blank at its end is passed on unchanged, as before. The library
        refuses that one too; :meth:`cut` then takes the key out of the error text.
        """
        self.refuse_unusable(
            key,
            ValueError,
            f"the key for {secret_ref} has a line break or another character that no API "
            "key can have; onex did not send it. Give the key again, as one line",
        )
