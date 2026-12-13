# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Compare a synthetic event's published and stored length (OMN-24302).

RULING 2026-12-06T22:19:23Z: the full payload is captured and redaction was
never decided. A scheduled caller publishes one synthetic event with a long
body, reads its rows back and hands both measurements here. Any shortfall,
digest mismatch, truncation flag or redaction state is a cut, and each is named.

Pure: the same request gives the same result; the caller does the reading.
"""

from __future__ import annotations

from ..models import ModelContentLengthParityRequest, ModelContentLengthParityResult


class HandlerContentLengthParity:
    """Judge parity; never read or publish."""

    def handle(
        self, request: ModelContentLengthParityRequest
    ) -> ModelContentLengthParityResult:
        reasons: list[str] = []
        if request.stored_chars != request.published_chars:
            reasons.append("length-differs")
        if (
            request.published_sha256 is not None
            and request.stored_sha256 is not None
            and request.published_sha256 != request.stored_sha256
        ):
            reasons.append("digest-differs")
        if request.stored_truncated:
            reasons.append("stored-truncated")
        if request.stored_redaction_state is not None:
            reasons.append("redaction-state-present")
        return ModelContentLengthParityResult(
            verdict="cut" if reasons else "whole",
            reasons=tuple(reasons),
            published_chars=request.published_chars,
            stored_chars=request.stored_chars,
        )
