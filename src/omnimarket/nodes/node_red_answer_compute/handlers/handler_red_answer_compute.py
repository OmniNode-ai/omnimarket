# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Handler of node_red_answer_compute."""

from __future__ import annotations

from datetime import (
    datetime,
)

from omnimarket.nodes.node_red_answer_compute.models.model_red_answer_compute import (
    ModelRedAnswerComputeRequest,
    ModelRedAnswerComputeResult,
)


class HandlerRedAnswerCompute:
    """Handler of the node."""

    def handle(
        self,
        request: ModelRedAnswerComputeRequest,
    ) -> ModelRedAnswerComputeResult:
        red_answered_by_later_pending_value = red_answered_by_later_pending(
            red_end=request.red_end,
            pending_starts=request.pending_starts,
        )
        return ModelRedAnswerComputeResult(
            red_answered_by_later_pending=red_answered_by_later_pending_value,
        )

    def red_answered_by_later_pending(
        self, red_end: str, pending_starts: tuple[str, ...]
    ) -> bool:
        """The protocol's way in to the one decision, for a caller that holds the node."""
        return red_answered_by_later_pending(red_end, pending_starts)


def red_answered_by_later_pending(
    red_end: str,
    pending_starts: tuple[str, ...],
) -> bool:
    """Whether a pending run recorded a start later than the failed check ended (OMN-28851)."""
    if not red_end:
        return False
    try:
        end = datetime.fromisoformat(red_end)
    except (TypeError, ValueError):
        return False
    if end.tzinfo is None or end.utcoffset() is None:
        return False
    for start_text in pending_starts:
        if not start_text:
            continue
        try:
            start = datetime.fromisoformat(start_text)
        except (TypeError, ValueError):
            continue
        if start.tzinfo is None or start.utcoffset() is None:
            continue
        if start > end:
            return True
    return False
