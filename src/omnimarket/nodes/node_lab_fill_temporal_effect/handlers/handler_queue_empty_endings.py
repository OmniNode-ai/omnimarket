# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Whether a queue line was already worked in a row with nothing found to change (OMN-28209).

It reads nothing and keeps nothing: the launch step passes in the line and the ticket's endings. A line is refused only
when each of the newest ``in_a_row`` jobs ended empty, delivered every label the line names (a line that names none:
named none either, or delivered every quoted criterion) and quoted the same criterion lines as the line does. A job ended
empty when every closing row it wrote says ``done``, one says ``rsd-check=NO-CHANGE`` and none names another check result.
A line that continues a pull request is always sent, and so is every line in doubt.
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

#: A quoted criterion: after a checkbox, or plain with its colon.
_CRITERION = re.compile(r"^>\s*(?:-\s*\[[ xX]?\]\s*(AC\d+)\b|(AC\d+)\s*:)")
_NOTHING_TO_CHANGE = "NO-CHANGE"


def _criterion_lines(block: str, labels: Sequence[str]) -> dict[str, str] | None:
    """The quoted lines of ``labels``, or of every criterion when none is named, white space collapsed.

    None when a named label has no line, or the block quotes no criterion at all.
    """
    found: dict[str, str] = {}
    for raw in block.splitlines():
        line = " ".join(raw.split())
        if match := _CRITERION.match(line):
            label = match[1] or match[2]
            # Every line of a label is compared: a later quoted line never hides an earlier one.
            found[label] = f"{found[label]}\n{line}" if label in found else line
    if not labels:
        return found or None
    if any(label not in found for label in labels):
        return None
    return {label: found[label] for label in labels}


def _ended_empty(ending: ModelJobEnding) -> bool:
    closings = [(ending.outcome, ending.rsd_check)]
    closings += [(row.outcome, row.rsd_check) for row in ending.other_closings]
    return all(outcome == "done" for outcome, _ in closings) and {
        check for _, check in closings if check
    } == {_NOTHING_TO_CHANGE}


def _named(ending: ModelJobEnding) -> str:
    return f"{ending.lane} at {ending.ended_at.astimezone(UTC):%Y-%m-%dT%H:%M:%SZ}"


class HandlerQueueEmptyEndings:
    """A refusal only for a line whose newest jobs were all empty on unchanged criteria."""

    def handle(self, request: ModelEmptyEndingsRequest) -> ModelEmptyEndingsResult:
        if request.continues:
            return ModelEmptyEndingsResult(exempt=True)
        send = ModelEmptyEndingsResult()
        newest = request.endings[: request.in_a_row]
        asked = _criterion_lines(request.criteria, request.labels)
        if len(newest) < request.in_a_row or asked is None:
            return send
        for ending in newest:
            if not _ended_empty(ending):
                return send
            if request.labels:
                if not set(request.labels) <= set(ending.labels):
                    return send
            # A job that delivered part of the ticket says nothing about the rest of it.
            elif ending.labels and not set(asked) <= set(ending.labels):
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
