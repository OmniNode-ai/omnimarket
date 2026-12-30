# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Cuts the keys a call was made with out of what the server answered (OMN-28736).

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


def _written_forms_of(secret: str) -> re.Pattern[str]:
    """The key as it is, or as JSON writes it: ``\\/`` or ``\\u002B``, also JSON in JSON.

    JSON in JSON in JSON has at most 8 backslashes before a sign. The run has that length,
    because a run without an end makes a long row of backslashes very slow."""
    return re.compile(
        "".join(
            sign
            if sign.isalnum()
            else rf"(?:\\{{0,8}}{re.escape(sign)}|(?i:\\{{1,8}}u{ord(sign):04x}))"
            for sign in secret
        )
    )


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
