# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A gap read twice the same becomes one ``trigger needed: <step>`` queue line (OMN-22478).

Pure: no clock, no state, no I/O. A change in an unintegrated state whose gap text (whitespace collapsed) is the same
in the previous and the current pass is waiting on a step no reading lane can take. It gets one queue line, once
(``already_queued`` keys get none), and leaves the next reading batch; every other current change stays in it.
"""

from __future__ import annotations

from omnimarket.models.integration_reading import (
    UNINTEGRATED_STATES,
    ModelIntegrationReading,
    ModelTriggerLine,
    ModelTriggerNeededRequest,
    ModelTriggerNeededResult,
)

TRIGGER_PREFIX = "trigger needed: "


def _gap(reading: ModelIntegrationReading) -> str:
    return " ".join(reading.gap.split())


class HandlerTriggerNeeded:
    """``handle(request) -> result``."""

    def handle(self, request: ModelTriggerNeededRequest) -> ModelTriggerNeededResult:
        previous = {r.key: r for r in request.previous}
        queued = set(request.already_queued)
        lines: list[ModelTriggerLine] = []
        excluded: set[str] = set()
        for reading in request.current:
            if reading.state not in UNINTEGRATED_STATES or not _gap(reading):
                continue
            held = previous.get(reading.key)
            repeated = held is not None and _gap(held) == _gap(reading)
            if reading.key in queued:
                excluded.add(reading.key)
            elif repeated:
                excluded.add(reading.key)
                lines.append(
                    ModelTriggerLine(
                        key=reading.key, line=f"{TRIGGER_PREFIX}{reading.step}"
                    )
                )
        return ModelTriggerNeededResult(
            trigger_lines=tuple(sorted(lines, key=lambda t: t.key)),
            excluded=tuple(sorted(excluded)),
            next_batch=tuple(
                sorted({r.key for r in request.current} - excluded),
            ),
        )


__all__ = ["TRIGGER_PREFIX", "HandlerTriggerNeeded"]
