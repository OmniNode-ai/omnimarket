# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-21049 evaluator seam: the published event must say which tick it answers.

The evaluator used to publish an evaluation with no ``session_id``,
``correlation_id`` or ``phase_name``, so the orchestrator refused it and no
tick-completed event followed. These cases fail on that source.
"""

from __future__ import annotations

from uuid import uuid4

import pytest
from omnibase_core.enums import EnumNodeKind

from omnimarket.nodes.node_session_phase_evaluator.handlers.handler_session_phase_evaluator import (
    HandlerSessionPhaseEvaluator,
)
from tests.nodes.session_phase_runtime_support import publish_through_runtime


@pytest.mark.integration
@pytest.mark.asyncio
async def test_evaluated_event_carries_the_tick_identity() -> None:
    session_id = f"fictional-{uuid4()}"
    correlation_id = str(uuid4())

    published = await publish_through_runtime(
        HandlerSessionPhaseEvaluator(),
        EnumNodeKind.COMPUTE,
        "onex.cmd.omnimarket.session-phase-evaluate.v1",
        {
            "session_id": session_id,
            "correlation_id": correlation_id,
            "phase_name": "merge",
            "max_duration_minutes": 60,
            "elapsed_minutes": 5.0,
            "exit_condition_statuses": {"probe": False},
        },
    )

    assert [topic for topic, _ in published] == [
        "onex.evt.omnimarket.session-phase-evaluated.v1"
    ]
    event = published[0][1]
    assert event["session_id"] == session_id
    assert event["correlation_id"] == correlation_id
    assert event["phase_name"] == "merge"
    assert event["action"] == "no_action"
