# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Whether a queue line was already worked in a row with nothing found to change (OMN-28209).

It reads nothing and keeps nothing: the launch step passes in the line and the ticket's endings. A line is refused only
when the newest ``in_a_row`` endings all ended ``done`` with ``rsd-check=NO-CHANGE``, each delivered every label the line
names, and each quoted the same criterion lines as the line does. Every doubt sends the line.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import UTC

from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_empty_endings import (
    ModelEmptyEndingsRequest,
    ModelEmptyEndingsResult,
    ModelJobEnding,
)

_CRITERION = re.compile(r"^>\s*-\s*\[[ xX]?\]\s*(AC\d+)\b")
_EMPTY = ("done", "NO-CHANGE")


def _criterion_lines(block: str, labels: Sequence[str]) -> dict[str, str] | None:
    """The quoted lines of ``labels``, or of every criterion when none is named, white space collapsed.

    None when a named label has no line, or the block quotes no criterion at all.
    """
    found: dict[str, str] = {}
    for raw in block.splitlines():
        line = " ".join(raw.split())
        if match := _CRITERION.match(line):
            found[match[1]] = line
    if not labels:
        return found or None
    if any(label not in found for label in labels):
        return None
    return {label: found[label] for label in labels}


def _named(ending: ModelJobEnding) -> str:
    return f"{ending.lane} at {ending.ended_at.astimezone(UTC):%Y-%m-%dT%H:%M:%SZ}"


class HandlerQueueEmptyEndings:
    """A refusal only for a line whose newest endings were all empty on unchanged criteria."""

    def handle(self, request: ModelEmptyEndingsRequest) -> ModelEmptyEndingsResult:
        send = ModelEmptyEndingsResult()
        newest = request.endings[: request.in_a_row]
        asked = _criterion_lines(request.criteria, request.labels)
        if len(newest) < request.in_a_row or asked is None:
            return send
        for ending in newest:
            if (ending.outcome, ending.rsd_check) != _EMPTY:
                return send
            if not set(request.labels) <= set(ending.labels):
                return send
            if ending.criteria is None:
                return send
            if _criterion_lines(ending.criteria, request.labels) != asked:
                return send
        jobs = ", ".join(_named(ending) for ending in newest)
        return ModelEmptyEndingsResult(
            refusal=f"empty-endings: {jobs} ended done with nothing to change on unchanged criteria"
        )


__all__ = ["HandlerQueueEmptyEndings"]
