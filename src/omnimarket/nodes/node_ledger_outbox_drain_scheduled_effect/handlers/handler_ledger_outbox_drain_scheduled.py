# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ledger outbox drain on the runtime's schedule.

handle takes the runtime tick. A tick inside the overlay's interval (60 seconds) returns nothing; the tick that is due drains
the outbox of the main ledgers and of every lane-private ledger once and returns the run event: completed when no outbox is
past the overlay's bound, failed naming each outbox whose oldest parked row is older than it (those files stay in place and
are not retried). A missing overlay refuses once and returns nothing.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import Literal

from omnibase_infra.runtime.models.model_runtime_tick import ModelRuntimeTick

from omnimarket.handlers.ledger_outbox_drain_scheduled_tick import (
    ModelOutboxDrainTickOutcome,
    Sender,
    run_outbox_drain_tick,
)
from omnimarket.handlers.overlay_store.overlay_errors import (
    SETTINGS_UNLOADABLE_ERRORS,
    NodeOverlayError,
    NodeOverlayNotFoundError,
)
from omnimarket.handlers.schedule_gate import ScheduleGate
from omnimarket.handlers.scheduled_overlay_refusal import ScheduledOverlayRefusalLatch
from omnimarket.models.overlay_documents.model_ledger_outbox_drain_schedule_overlay import (
    ModelLedgerOutboxDrainScheduleOverlay,
)
from omnimarket.models.schedule_trigger.model_schedule_trigger import (
    ModelScheduleRunEvent,
)

NODE_NAME = "node_ledger_outbox_drain_scheduled_effect"


class HandlerLedgerOutboxDrainScheduled:
    """Gate on the schedule, drain every named outbox once, return the run event."""

    def __init__(
        self,
        *,
        gate: ScheduleGate | None = None,
        sender: Sender | None = None,
        environ: Mapping[str, str] | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._gate = gate or ScheduleGate(
            NODE_NAME, model=ModelLedgerOutboxDrainScheduleOverlay, environ=environ
        )
        self._sender = sender
        self._clock = clock
        self._refusals = ScheduledOverlayRefusalLatch(NODE_NAME)

    def _event(
        self,
        request: ModelRuntimeTick,
        outcome: Literal["completed", "failed"],
        detail: str,
    ) -> ModelScheduleRunEvent:
        return self._gate.run_event(
            tick_id=str(request.tick_id),
            scheduled_for=request.now,
            fired_at=self._clock(),
            outcome=outcome,
            detail=detail,
        )

    async def handle(self, request: ModelRuntimeTick) -> ModelScheduleRunEvent | None:
        try:
            overlay = self._gate.declaration()
            if not isinstance(overlay, ModelLedgerOutboxDrainScheduleOverlay):
                raise NodeOverlayNotFoundError(
                    f"{NODE_NAME}: the overlay is not a ledger outbox drain schedule overlay"
                )
        except SETTINGS_UNLOADABLE_ERRORS as exc:
            self._refusals.refuse(exc)
            return None
        self._refusals.recovered()
        now = request.now.astimezone(UTC)
        if not self._gate.due(now):
            return None
        self._gate.mark(now)
        try:
            result: ModelOutboxDrainTickOutcome = run_outbox_drain_tick(
                overlay, now=now, sender=self._sender
            )
        except NodeOverlayError:
            return self._event(
                request, "failed", "the ledger outbox drain overlay could not be read"
            )
        except Exception as exc:
            return self._event(
                request, "failed", f"the outbox drain pass raised {type(exc).__name__}"
            )
        return self._event(
            request, "failed" if result.failed else "completed", result.detail
        )


__all__: list[str] = ["HandlerLedgerOutboxDrainScheduled"]
