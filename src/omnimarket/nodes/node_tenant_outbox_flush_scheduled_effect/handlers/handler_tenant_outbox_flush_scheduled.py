# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The tenant outbox flush on the runtime's schedule.

handle takes the runtime tick. A tick inside the schedule overlay's interval returns nothing; the tick that is due builds the
flush handler from the flush node's own overlay (store and bus) and runs one pass with that overlay's batch limit, then
closes what it opened. The run event is completed when the pass ended flushed or with nothing to flush, and failed for every
other typed outcome or an overlay that cannot be read, naming it. A missing schedule overlay refuses once and returns nothing.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime
from typing import Literal

from omnibase_infra.runtime.models.model_runtime_tick import ModelRuntimeTick

from omnimarket.handlers.overlay_store.overlay_errors import (
    SETTINGS_UNLOADABLE_ERRORS,
    NodeOverlayError,
    NodeOverlayNotFoundError,
)
from omnimarket.handlers.schedule_gate import ScheduleGate
from omnimarket.handlers.scheduled_overlay_refusal import ScheduledOverlayRefusalLatch
from omnimarket.handlers.tenant_outbox_flush_scheduled_tick import (
    ModelTenantOutboxFlushTickOutcome,
    run_tenant_outbox_flush_tick,
)
from omnimarket.models.overlay_documents.model_tenant_outbox_flush_schedule_overlay import (
    ModelTenantOutboxFlushScheduleOverlay,
)
from omnimarket.models.schedule_trigger.model_schedule_trigger import (
    ModelScheduleRunEvent,
)

NODE_NAME = "node_tenant_outbox_flush_scheduled_effect"

PassRunner = Callable[[], Awaitable[ModelTenantOutboxFlushTickOutcome]]


class HandlerTenantOutboxFlushScheduled:
    """Gate on the schedule, run one flush pass, return the run event."""

    def __init__(
        self,
        *,
        gate: ScheduleGate | None = None,
        runner: PassRunner | None = None,
        environ: Mapping[str, str] | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._gate = gate or ScheduleGate(
            NODE_NAME, model=ModelTenantOutboxFlushScheduleOverlay, environ=environ
        )
        self._runner = runner or (lambda: run_tenant_outbox_flush_tick(environ=environ))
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
            if not isinstance(overlay, ModelTenantOutboxFlushScheduleOverlay):
                raise NodeOverlayNotFoundError(
                    f"{NODE_NAME}: the overlay is not a tenant outbox flush schedule overlay"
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
            result = await self._runner()
        except NodeOverlayError:
            return self._event(
                request, "failed", "the tenant outbox flush overlay could not be read"
            )
        except Exception as exc:
            return self._event(
                request, "failed", f"the outbox flush pass raised {type(exc).__name__}"
            )
        return self._event(
            request,
            "failed" if result.failed else "completed",
            result.detail,
        )


__all__: list[str] = ["HandlerTenantOutboxFlushScheduled"]
