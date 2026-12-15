# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Whether the act step runs its command for one action: at most once per action, whatever Temporal redelivers.

handle(ModelLandingPassActGuardRequest) -> ModelLandingPassActGuardDecision. The act record holds an intent mark,
written before the act command starts, and a done mark, written after it finishes. A done mark answers
``already_acted``; an intent mark with no done mark means a worker died inside the command, so it answers
``unknown_after_crash`` and runs nothing: a merge is never done twice, and the pass names the one it cannot vouch for.
"""

from __future__ import annotations

from omnimarket.nodes.node_landing_temporal_workflow.models.model_landing_temporal import (
    EnumLandingPassActOutcome,
    ModelLandingPassActGuardDecision,
    ModelLandingPassActGuardRequest,
)


class HandlerLandingPassActGuard:
    """Pure: the act record's two marks in, run or the outcome to answer out."""

    def handle(
        self, request: ModelLandingPassActGuardRequest
    ) -> ModelLandingPassActGuardDecision:
        if request.done_recorded:
            return ModelLandingPassActGuardDecision(
                run=False,
                outcome=EnumLandingPassActOutcome.ALREADY_ACTED,
                detail=f"{request.action_key} finished in an earlier delivery",
            )
        if request.intent_recorded:
            return ModelLandingPassActGuardDecision(
                run=False,
                outcome=EnumLandingPassActOutcome.UNKNOWN_AFTER_CRASH,
                detail=f"{request.action_key} started in an earlier delivery and never finished; not run again",
            )
        if not request.act_declared:
            return ModelLandingPassActGuardDecision(
                run=False,
                outcome=EnumLandingPassActOutcome.REFUSED,
                detail="no act command is declared (act_argv in contract.yaml is empty)",
            )
        return ModelLandingPassActGuardDecision(run=True)
