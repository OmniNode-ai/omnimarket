# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-21049 orchestrator seam: one published evaluation must complete one tick.

The orchestrator used to accept only an ``evaluations`` batch, so the bare event
the evaluator publishes was refused. The payload here is spelled out rather than
built from the evaluator, so this seam is judged on its own.

Limit of the ``no_action`` case: this entry point publishes only the contract's
terminal topic. The transition and halt intents travel inside the handler result
and reach no topic of their own for any action, so the absence asserted here does
not by itself show that ``no_action`` is what withheld them. The handler-level
control below shows that the two actions do differ in the handler's result.
"""

from __future__ import annotations

from typing import Any
from uuid import uuid4

import pytest
from omnibase_core.enums import EnumNodeKind

from omnimarket.nodes.node_session_phase_orchestrator.handlers.handler_session_phase_orchestrator import (
    HandlerSessionPhaseOrchestrator,
)
from omnimarket.nodes.node_session_phase_orchestrator.models.model_orchestrator_input import (
    ModelSessionPhaseOrchestratorInput,
)
from tests.nodes.session_phase_runtime_support import publish_through_runtime

_TOPIC_EVALUATED = "onex.evt.omnimarket.session-phase-evaluated.v1"
_TOPIC_HALT = "onex.cmd.omnimarket.session-halt-required.v1"
_TOPIC_TICK_COMPLETED = "onex.evt.omnimarket.session-orchestrator-tick-completed.v1"


def _evaluated_event(action: str) -> dict[str, Any]:
    return {
        "session_id": f"fictional-{uuid4()}",
        "correlation_id": str(uuid4()),
        "phase_name": "merge",
        "action": action,
        "reason": "synthetic tick",
        "next_phase": None,
        "budget_elapsed_pct": 8,
        "elapsed_seconds": 300.0,
    }


@pytest.mark.integration
@pytest.mark.asyncio
async def test_no_action_publishes_one_tick_completed_and_nothing_else() -> None:
    event = _evaluated_event("no_action")

    published = await publish_through_runtime(
        HandlerSessionPhaseOrchestrator(),
        EnumNodeKind.ORCHESTRATOR,
        _TOPIC_EVALUATED,
        event,
    )

    assert [topic for topic, _ in published] == [_TOPIC_TICK_COMPLETED]
    tick = published[0][1]
    assert tick["session_ids"] == [event["session_id"]]
    assert tick["correlation_id"] == event["correlation_id"]
    assert tick["tick_outcome"] == "no_action"


@pytest.mark.unit
def test_no_action_adds_no_halt_intent_where_halt_required_does() -> None:
    handler = HandlerSessionPhaseOrchestrator()

    def intent_topics(action: str) -> list[str]:
        request = ModelSessionPhaseOrchestratorInput.model_validate(
            _evaluated_event(action)
        )
        return [command.topic for command in handler.handle(request).commands]

    assert intent_topics("halt_required") == [_TOPIC_HALT, _TOPIC_TICK_COMPLETED]
    assert intent_topics("no_action") == [_TOPIC_TICK_COMPLETED]
