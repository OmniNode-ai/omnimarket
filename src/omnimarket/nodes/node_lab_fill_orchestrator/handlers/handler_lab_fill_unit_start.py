# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A stored unit that just became ``sent`` gets its command; each tick asks about it (OMN-28431).

node_lab_fill_unit_reducer writes a unit's row once and says so with the command on the
state event. This route sends that command and the dispatched event, and remembers the
unit key until a later state. Each runtime tick asks the reducer about every remembered
unit, with the tick's time and the stored limit; the reducer decides. Without the stored
limit the tick is refused, naming the key.

A tick stamped before its unit was remembered is not counted: a consumer that reads old
ticks would otherwise start the wait in the past. The remembered keys live in this
process, shared by both routes. A restarted process does not ask about a unit that was
sent before it, so such a unit stays ``sent``.
"""

from __future__ import annotations

import datetime as dt
import uuid

from omnibase_core.models.dispatch.model_handler_output import ModelHandlerOutput
from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope
from omnibase_infra.runtime.models.model_runtime_tick import ModelRuntimeTick

from omnimarket.handlers.overlay_store.customer_path_settings import (
    load_store_setting,
)
from omnimarket.handlers.overlay_store.overlay_errors import NodeOverlayError
from omnimarket.models.model_lab_fill_work_unit import (
    ModelLabFillUnitCheckDue,
    ModelLabFillUnitDispatched,
    ModelLabFillUnitState,
)
from omnimarket.models.overlay_documents.model_lab_fill_orchestrator_overlay import (
    ModelLabFillOrchestratorOverlay,
)

from .contract_config import (
    check_due_topic,
    dispatched_topic,
    work_unit_command_topic,
)

_SETTINGS_RECORD = "node_lab_fill_orchestrator"


def load_not_taken_limit() -> int:
    """The stored limit in seconds; an unread record refuses, naming the key."""
    try:
        return load_store_setting(
            _SETTINGS_RECORD, ModelLabFillOrchestratorOverlay
        ).not_taken_after_seconds
    except NodeOverlayError as exc:
        raise ValueError(
            f"refused: {_SETTINGS_RECORD}.not_taken_after_seconds is not readable "
            f"from the settings store ({exc})"
        ) from exc


#: Unit key to when it was remembered. The runtime builds one handler per route.
_WAITING: dict[str, dt.datetime] = {}


def _utc_now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


class HandlerLabFillUnitStart:
    """ORCHESTRATOR handler: a sent state becomes its command; a tick becomes checks."""

    def handle(
        self, request: ModelLabFillUnitState | ModelRuntimeTick
    ) -> ModelHandlerOutput[None]:
        if isinstance(request, ModelRuntimeTick):
            return self._check_waiting(request)
        if request.state == "sent":
            _WAITING.setdefault(request.work_unit_id, _utc_now())
        else:
            _WAITING.pop(request.work_unit_id, None)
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

    def _check_waiting(self, tick: ModelRuntimeTick) -> ModelHandlerOutput[None]:
        events: list[ModelEventEnvelope[object]] = []
        keys = sorted(k for k, at in _WAITING.items() if tick.now >= at)
        if keys:
            limit = load_not_taken_limit()
            events = [
                ModelEventEnvelope(
                    payload=ModelLabFillUnitCheckDue(
                        work_unit_id=key,
                        tick_now=int(tick.now.timestamp()),
                        limit_seconds=limit,
                    ),
                    correlation_id=uuid.uuid5(uuid.NAMESPACE_URL, key),
                    event_type=check_due_topic(),
                )
                for key in keys
            ]
        return ModelHandlerOutput.for_orchestrator(
            input_envelope_id=tick.tick_id,
            correlation_id=tick.correlation_id,
            handler_id="node_lab_fill_orchestrator.check_waiting_units",
            events=tuple(events),
        )


__all__: list[str] = ["HandlerLabFillUnitStart", "load_not_taken_limit"]
