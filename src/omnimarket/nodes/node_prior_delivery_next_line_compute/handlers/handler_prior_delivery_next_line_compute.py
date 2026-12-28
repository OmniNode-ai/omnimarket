# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Handler of node_prior_delivery_next_line_compute."""

from __future__ import annotations

from omnimarket.models.model_prior_delivery_look import (
    ModelPriorDeliveryCandidate,
    ModelPriorDeliveryCompletedKey,
    ModelPriorDeliveryNextLineComputeRequest,
    ModelPriorDeliveryNextLineComputeResult,
    ModelPriorDeliveryPlace,
)


class HandlerPriorDeliveryNextLineCompute:
    """Handler of the node."""

    def handle(
        self,
        request: ModelPriorDeliveryNextLineComputeRequest,
    ) -> ModelPriorDeliveryNextLineComputeResult:
        next_line_value = next_line(
            lines=request.lines,
            completed=request.completed,
            place=request.place,
            looked=request.looked,
        )
        return ModelPriorDeliveryNextLineComputeResult(
            next_line=next_line_value,
        )


def next_line(
    *,
    lines: tuple[ModelPriorDeliveryCandidate, ...],
    completed: tuple[ModelPriorDeliveryCompletedKey, ...],
    place: ModelPriorDeliveryPlace | None,
    looked: tuple[str, ...],
) -> ModelPriorDeliveryPlace | None:
    """The next line a pass looks at, or None when none is left."""
    ordered = sorted(lines, key=lambda line: line.position)
    looked_set = set(looked)
    completed_keys = {
        (key.line_id, key.text_digest, key.commit_key) for key in completed
    }

    def choosable(line: ModelPriorDeliveryCandidate) -> bool:
        if not line.code:
            return False
        if line.line_id in looked_set:
            return False
        if (
            line.commit_key is not None
            and (line.line_id, line.text_digest, line.commit_key) in completed_keys
        ):
            return False
        return True

    candidates = [line for line in ordered if choosable(line)]
    if not candidates:
        return None

    if place is None:
        chosen = candidates[0]
    else:
        current = next((line for line in lines if line.line_id == place.line_id), None)
        if current is not None:
            after = [line for line in candidates if line.position > current.position]
            chosen = after[0] if after else candidates[0]
        else:
            at_or_after = [
                line for line in candidates if line.position >= place.position
            ]
            chosen = at_or_after[0] if at_or_after else candidates[0]

    return ModelPriorDeliveryPlace(line_id=chosen.line_id, position=chosen.position)
