# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed refusal for an ambiguous graded span (OMN-27778)."""

from __future__ import annotations

from omnimarket.enums.enum_response_ambiguity_kind import EnumResponseAmbiguityKind


class ResponseAmbiguityError(ValueError):
    """The graded span is ambiguous and must not be re-scanned.

    Carries the exact graded span (``span``) and its parsed parent value
    (``value``) so the evidence is never lost to a second scan.
    """

    def __init__(
        self, kind: EnumResponseAmbiguityKind, span: str, value: object
    ) -> None:
        super().__init__(f"AMBIGUOUS_RESPONSE: {kind.value} in graded span")
        self.kind = kind
        self.span = span
        self.value = value
