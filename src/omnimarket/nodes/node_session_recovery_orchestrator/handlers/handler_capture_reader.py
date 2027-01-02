# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read operator captures from ledger lines via the shared raw-row join."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import datetime

from omnimarket.handlers.operator_capture_raw_rows import read_captures
from omnimarket.models.operator_capture import ModelCapturesReadRequest
from omnimarket.nodes.node_session_recovery_orchestrator.models import (
    ModelCapture,
    ModelRecoveryCapturesResult,
)

_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


class HandlerLedgerCaptureReader:
    """Operator captures since a time, from ledger lines supplied by a callable."""

    def __init__(self, *, ledger_lines: Callable[[], Sequence[str]]) -> None:
        self._ledger_lines = ledger_lines

    def captures(self, since: datetime) -> tuple[ModelCapture, ...]:
        return self.handle(
            ModelCapturesReadRequest(rows=tuple(self._ledger_lines()), since=since)
        ).captures

    def handle(self, request: ModelCapturesReadRequest) -> ModelRecoveryCapturesResult:
        result = read_captures(request)
        captures: list[ModelCapture] = []
        for capture in result.captures:
            text = capture.text
            if not capture.complete:
                text = (
                    f"[incomplete: {capture.parts_found} of "
                    f"{capture.parts_expected} parts] " + text
                )
            captures.append(
                ModelCapture(
                    stamp=capture.said.strftime(_FORMAT),
                    prompt_id=capture.prompt_id,
                    text=text,
                )
            )
        return ModelRecoveryCapturesResult(captures=tuple(captures))


__all__ = ["HandlerLedgerCaptureReader"]
