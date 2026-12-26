# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A stored unit that just became ``sent`` gets its command (OMN-28431).

node_lab_fill_unit_reducer writes a unit's row once and says so with the command on the
state event. This route sends that command and the dispatched event. It decides nothing
and keeps nothing; every other state is left alone.
"""

from __future__ import annotations

import uuid

from omnibase_core.models.dispatch.model_handler_output import ModelHandlerOutput
from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope

from omnimarket.models.model_lab_fill_work_unit import (
    ModelLabFillUnitDispatched,
    ModelLabFillUnitState,
)

from .contract_config import dispatched_topic, work_unit_command_topic


class HandlerLabFillUnitStart:
    """ORCHESTRATOR handler: a sent state becomes its dispatched event and command."""

    def handle(self, request: ModelLabFillUnitState) -> ModelHandlerOutput[None]:
        correlation_id = uuid.uuid5(uuid.NAMESPACE_URL, request.work_unit_id)
        events: tuple[ModelEventEnvelope[object], ...] = ()
        command = request.command
        if request.state == "sent" and command is not None:
            dispatched = ModelLabFillUnitDispatched(
                work_unit_id=request.work_unit_id,
                lane=request.lane,
                ticket=request.ticket,
                dispatched_to=command.target_host,
            )
            events = tuple(
                ModelEventEnvelope(
                    payload=payload, correlation_id=correlation_id, event_type=topic
                )
                for payload, topic in (
                    (dispatched, dispatched_topic()),
                    (command, work_unit_command_topic()),
                )
            )
        return ModelHandlerOutput.for_orchestrator(
            input_envelope_id=correlation_id,
            correlation_id=correlation_id,
            handler_id="node_lab_fill_orchestrator.start_planned_unit",
            events=events,
        )


__all__: list[str] = ["HandlerLabFillUnitStart"]
