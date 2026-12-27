# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The run steps of a delegation this orchestrator finished (OMN-27474 AC28).

A run that enters through the gateway is numbered nowhere else: only the
client's runtime port numbered steps (OMN-19972), after it received the
terminal, and the gateway waits for the same terminal and numbers nothing. So
whichever dispatcher publishes a terminal also publishes the run's steps,
numbered from that terminal by the code the client uses
(``run_steps_from_terminal``), under the delegation's recorded tenant.

Best-effort, like the recorder: a run with no recorded tenant gets no steps
rather than an invented owner, and a step that cannot be built or published is
a gap on the page, never a failed terminal dispatch.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, cast
from uuid import UUID, uuid5

from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope

# OMN-27474: the shared helper, not the dispatcher package's copy. Importing anything
# under dispatchers/ runs that package's __init__, which imports this module back.
from omnibase_infra.utils.util_topic_event_type import derive_event_type_from_topic
from pydantic import BaseModel

from omnimarket.models.model_delegation_run_step import ModelDelegationRunStep
from omnimarket.nodes.node_delegate_skill_orchestrator.run_step_recorder import (
    RunStepRecorder,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.run_steps_from_terminal import (
    BufferedRunStepPublisher,
    flatten_terminal_payload,
    record_bus_run,
)
from omnimarket.nodes.node_delegation_orchestrator.contract_topics import (
    TOPIC_ID_DELEGATION_RUN_STEP,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_delegation_result import (
    ModelDelegationCompleted,
    ModelDelegationFailed,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_delegation_terminal_v2 import (
    ModelDelegationTerminalCompletedV2,
    ModelDelegationTerminalFailedRoutedV2,
    ModelDelegationTerminalFailedUnroutedV2,
)

if TYPE_CHECKING:
    from omnibase_core.protocols.event_bus import ProtocolEventEnvelope
    from omnibase_core.protocols.event_bus.protocol_event_bus import ProtocolEventBus

    from omnimarket.nodes.node_delegation_orchestrator.handlers.handler_delegation_workflow import (
        HandlerDelegationWorkflow,
    )

__all__ = ["publish_run_steps", "run_steps_for_terminal"]

logger = logging.getLogger(__name__)

# The v1 pair first: it is the terminal the client's port numbers from, so both
# sides number one run from the same payload shape.
_TERMINALS: tuple[tuple[type[BaseModel], str], ...] = (
    (ModelDelegationCompleted, "completed"),
    (ModelDelegationFailed, "failed"),
    (ModelDelegationTerminalCompletedV2, "completed"),
    (ModelDelegationTerminalFailedRoutedV2, "failed"),
    (ModelDelegationTerminalFailedUnroutedV2, "failed"),
)


def _terminal(events: Sequence[BaseModel]) -> tuple[BaseModel, str] | None:
    for cls, status in _TERMINALS:
        for event in events:
            if type(event) is cls:
                return event, status
    return None


def run_steps_for_terminal(
    events: Sequence[BaseModel],
    *,
    handler: HandlerDelegationWorkflow,
    correlation_id: UUID,
    tenant_id: str | None,
) -> list[ModelDelegationRunStep]:
    """The steps of the run these events finish, or none when they finish no run."""
    found = _terminal(events)
    if found is None:
        return []
    terminal, status = found
    if not tenant_id:
        logger.warning(
            "run steps of correlation_id=%s not published: the delegation recorded no tenant",
            correlation_id,
        )
        return []
    try:
        flat = flatten_terminal_payload(terminal.model_dump(mode="json"))
        start = handler.recorded_run_start(correlation_id)
        if start is not None:
            started_at, task_type = start
        else:
            latency = flat.get("latency_ms")
            elapsed = latency if isinstance(latency, int) and latency >= 0 else 0
            started_at = datetime.now(UTC) - timedelta(milliseconds=elapsed)
            task_type = str(flat.get("task_type") or "unknown")
        # OMN-27474 AC39: the terminal does not carry the route's model list.
        candidates = handler.recorded_route_candidates(correlation_id)
        elapsed_s = max(0.0, (datetime.now(UTC) - started_at).total_seconds())
        buffer = BufferedRunStepPublisher()
        record_bus_run(
            RunStepRecorder(
                tenant_id=tenant_id,
                correlation_id=correlation_id,
                publisher=buffer,
                store=None,
                started_at=started_at,
                started_monotonic=time.monotonic() - elapsed_s,
            ),
            task_type=task_type,
            status=status,
            flat=flat,
            started_at=started_at,
            candidates=candidates,
        )
        return [
            ModelDelegationRunStep.model_validate(step.payload)
            for step in buffer.pending
        ]
    except Exception:
        logger.warning(
            "run steps of correlation_id=%s could not be derived",
            correlation_id,
            exc_info=True,
        )
        return []


async def publish_run_steps(
    bus: ProtocolEventBus,
    steps: Sequence[ModelDelegationRunStep],
    *,
    correlation_id: UUID,
    tenant_id: str | None,
) -> None:
    """Publish each step on its own guard; a refused step never fails the dispatch."""
    for step in steps:
        try:
            envelope: ModelEventEnvelope[object] = ModelEventEnvelope(
                envelope_id=uuid5(
                    correlation_id, f"ModelDelegationRunStep:{step.step_sequence}"
                ),
                payload=step,
                correlation_id=correlation_id,
                event_type=derive_event_type_from_topic(TOPIC_ID_DELEGATION_RUN_STEP)
                or TOPIC_ID_DELEGATION_RUN_STEP,
                envelope_timestamp=datetime.now(UTC),
                tenant_id=tenant_id,
            )
            await bus.publish_envelope(
                envelope=cast("ProtocolEventEnvelope[object]", envelope),
                topic=TOPIC_ID_DELEGATION_RUN_STEP,
            )
        except Exception:
            logger.warning(
                "run step %d of correlation_id=%s was not published",
                step.step_sequence,
                correlation_id,
                exc_info=True,
            )
