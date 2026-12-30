# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerMeteringSummaryRefreshOnTerminal: a finished delegation refreshes its day (OMN-17427).

A delegation terminal asks for its tenant's UTC day and the all-time row. A
terminal with no tenant or no time asks for nothing: there is no tenant row or
day to put it in, and the schedule's whole refresh reads every tenant anyway.

The delegation-completed and delegation-failed payloads carry no time field,
only their envelope does (read on the dev broker 2026-12-14, OMN-27551), so the
handler takes the envelope: the payload's own time wins when it has one, and
the envelope's timestamp is the producer-recorded time when it has none.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope

from omnimarket.models.model_metering_summary_refresh_requested import (
    EnumMeteringRefreshReason,
    ModelMeteringSummaryRefreshRequested,
)
from omnimarket.nodes.node_metering_summary_refresh_compute.models import (
    ModelDelegationTerminalRefreshTrigger,
)


class HandlerMeteringSummaryRefreshOnTerminal:
    """COMPUTE handler: delegation terminal in, its tenant's day refresh out."""

    def handle(
        self,
        request: ModelDelegationTerminalRefreshTrigger | ModelEventEnvelope[Any],
    ) -> ModelMeteringSummaryRefreshRequested | None:
        # The ModelEventEnvelope in this annotation is what makes the runtime hand
        # the handler its envelope; a bare payload model is validated from the
        # payload alone and the envelope time is lost.
        envelope_timestamp: datetime | None = None
        trigger: ModelDelegationTerminalRefreshTrigger
        if isinstance(request, ModelEventEnvelope):
            envelope_timestamp = request.envelope_timestamp
            trigger = ModelDelegationTerminalRefreshTrigger.model_validate(
                request.payload
            )
        else:
            trigger = request
        tenant = (trigger.tenant_id or "").strip()
        emitted_at = trigger.emitted_at or envelope_timestamp
        if not tenant or emitted_at is None:
            return None
        return ModelMeteringSummaryRefreshRequested(
            refresh_id=f"delegation-terminal-{trigger.correlation_id}",
            reason=EnumMeteringRefreshReason.DELEGATION_TERMINAL,
            tenant_ids=(tenant,),
            days=frozenset({emitted_at.astimezone(UTC).date()}),
            requested_at=emitted_at,
        )


__all__: list[str] = ["HandlerMeteringSummaryRefreshOnTerminal"]
