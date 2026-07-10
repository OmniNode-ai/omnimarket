# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""PR-review FSM REDUCER handler (OMN-13212 / B2).

Re-expresses the deleted ``node_pr_review_bot`` ``HandlerPrReviewBot`` FSM as a
canonical REDUCER node. Pure fold: ``(state, phase-advance event) -> new state``.
It owns the phase sequence, the phase-transition event, and the 3-failure circuit
breaker. No I/O, no bus, no DB — the reducer only updates the FSM state
projection; the orchestrator publishes the transition events over the bus.

Dispatch (thin contract+handler shape, OMN-14242):
  The runtime delivers the typed ``ModelPrReviewAdvanceCommand`` payload
  directly (already unwrapped from its envelope). The handler returns the
  advanced ``ModelPrReviewBotState`` directly; the runtime's
  ``_normalize_handler_result`` (omnibase_infra ``handler_wiring.py``)
  treats any plain typed ``BaseModel`` return as ``output_events =
  [result]`` and ``DispatchResultApplier.apply()`` publishes it to the
  contract's declared ``publish_topics`` — mirroring the REDUCER precedent
  ``HandlerRoutingIntent`` (``node_delegation_routing_reducer``), whose own
  docstring documents the identical mechanism.
"""

from __future__ import annotations

from omnimarket.nodes.node_pr_review_fsm_reducer.models.model_pr_review_advance_command import (
    ModelPrReviewAdvanceCommand,
)

# Re-exported so the golden-chain suite imports the pure fold helpers from the
# REDUCER handler (mirrors node_redeploy_fsm_reducer).
from omnimarket.review.pr_review_fsm import (
    ModelPhaseTransitionEvent,
    ModelPrReviewBotState,
    advance,
    make_verdict,
    start_state,
)

HANDLER_ID = "pr-review-fsm-reducer"


class HandlerPrReviewFsm:
    """Pure reducer: fold one phase-advance event into the FSM state projection.

    ``handle`` is the runtime dispatch entrypoint (handler_wiring resolves
    handle/handle_async, never __call__).
    """

    async def handle(
        self, payload: ModelPrReviewAdvanceCommand
    ) -> ModelPrReviewBotState:
        """Advance the FSM by one phase and return the new state."""
        new_state, _event = advance(
            payload.state,
            phase_success=payload.phase_success,
            error_message=payload.error_message,
            diff_hunks=payload.diff_hunks,
            findings=payload.findings,
            thread_states=payload.thread_states,
        )
        return new_state


__all__: list[str] = [
    "HANDLER_ID",
    "HandlerPrReviewFsm",
    "ModelPhaseTransitionEvent",
    "ModelPrReviewBotState",
    "advance",
    "make_verdict",
    "start_state",
]
