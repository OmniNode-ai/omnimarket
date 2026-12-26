# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One runtime tick in, one check-due event per waiting unit out (OMN-28431).

The stored rows say which units wait, so a restarted process asks about the same ones.
A tick stamped before a row was inserted does not ask about it: a consumer that reads
old ticks would otherwise count time in which the unit did not exist. The reducer alone
decides. A row is waiting and the limit is not stored: the tick is refused, naming the key.
"""

from __future__ import annotations

from omnibase_core.models.dispatch.model_handler_output import ModelHandlerOutput
from omnibase_infra.runtime.models.model_runtime_tick import ModelRuntimeTick

from omnimarket.handlers.overlay_store.customer_path_settings import (
    load_store_setting,
)
from omnimarket.handlers.overlay_store.overlay_errors import NodeOverlayError
from omnimarket.models.model_lab_fill_work_unit import ModelLabFillUnitCheckDue
from omnimarket.models.overlay_documents.model_lab_fill_orchestrator_overlay import (
    ModelLabFillOrchestratorOverlay,
)

from .waiting_unit_reader import PostgresWaitingUnitReader

_SETTINGS_RECORD = "node_lab_fill_orchestrator"
# Holds a connection and nothing about any unit.
_READER = PostgresWaitingUnitReader()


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


class HandlerLabFillWaitingUnits:
    """EFFECT handler: read the waiting rows, say which are due a check."""

    def handle(self, request: ModelRuntimeTick) -> ModelHandlerOutput[None]:
        events: tuple[ModelLabFillUnitCheckDue, ...] = ()
        keys = _READER.waiting(request.now)
        if keys:
            limit = load_not_taken_limit()
            events = tuple(
                ModelLabFillUnitCheckDue(
                    work_unit_id=key,
                    tick_now=int(request.now.timestamp()),
                    limit_seconds=limit,
                )
                for key in keys
            )
        return ModelHandlerOutput.for_effect(
            input_envelope_id=request.tick_id,
            correlation_id=request.correlation_id,
            handler_id="node_lab_fill_waiting_effect.read_waiting_units",
            events=events,
        )


__all__: list[str] = [
    "HandlerLabFillWaitingUnits",
    "load_not_taken_limit",
]
