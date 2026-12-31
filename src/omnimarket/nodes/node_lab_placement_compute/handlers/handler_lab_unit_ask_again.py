# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Handler of node_lab_unit_ask_again."""

from __future__ import annotations

from omnimarket.models.model_lab_unit_ask_again import (
    ModelNodeLabUnitAskAgainRequest,
    ModelNodeLabUnitAskAgainResult,
)


class HandlerNodeLabUnitAskAgain:
    """Handler of the node."""

    def handle(
        self,
        request: ModelNodeLabUnitAskAgainRequest,
    ) -> ModelNodeLabUnitAskAgainResult:
        ask_again_value = ask_again(
            sent_start_now=request.sent_start_now,
            on_completed_topic=request.on_completed_topic,
            unit_sent=request.unit_sent,
            unit_answered=request.unit_answered,
            host_sent=request.host_sent,
            target_answered=request.target_answered,
            host_answered=request.host_answered,
            status=request.status,
            refusal=request.refusal,
            exit_code=request.exit_code,
        )
        return ModelNodeLabUnitAskAgainResult(
            ask_again=ask_again_value,
        )


def ask_again(
    sent_start_now: str | None,
    on_completed_topic: bool,
    unit_sent: str,
    unit_answered: str,
    host_sent: str,
    target_answered: str,
    host_answered: str,
    status: str,
    refusal: str | None,
    exit_code: int | None,
) -> bool:
    """Whether the unit may be asked for again. True only when every one of these holds, else False: sent_start_now is not None; on_completed_topic is True; unit_answered equals unit_sent; target_answered equals host_sent; host_answered equals host_sent; status equals the text "refused"; refusal equals the text "place_taken"; exit_code is None."""
    return (
        sent_start_now is not None
        and on_completed_topic is True
        and unit_answered == unit_sent
        and target_answered == host_sent
        and host_answered == host_sent
        and status == "refused"
        and refusal == "place_taken"
        and exit_code is None
    )
