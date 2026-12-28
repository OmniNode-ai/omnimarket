# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The stopped-line fill's tick on the runtime's schedule (OMN-24029).

handle takes the runtime tick. A tick inside the overlay's interval returns nothing and does not move the last-run
time; the tick that is due builds the fill handler on the profile the overlay names, runs one fill tick and returns
the run event. A refused overlay, an unbound profile, or a live profile whose store DSN variable is unset, is a failed
run event that names it, never a silent skip.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import Any, Literal

from omnibase_infra.runtime.models.model_runtime_tick import ModelRuntimeTick
from omnibase_spi.protocols.storage import ProtocolOverlayStore

from omnimarket.handlers.floor_fill_scheduled_tick import (
    FloorFillProfileUnboundError,
    FloorFillStoreDsnUnsetError,
    run_floor_fill_tick,
)
from omnimarket.handlers.node_overlay_reader import (
    NodeOverlayError,
    NodeOverlayNotFoundError,
)
from omnimarket.handlers.overlay_store.declared_source import (
    resolve_declared_overlay_store,
)
from omnimarket.handlers.overlay_store.overlay_errors import (
    SETTINGS_UNLOADABLE_ERRORS,
)
from omnimarket.handlers.overlay_store.reader_store import StoreOverlayReader
from omnimarket.handlers.schedule_gate import ScheduleGate
from omnimarket.handlers.scheduled_overlay_refusal import ScheduledOverlayRefusalLatch
from omnimarket.models.schedule_trigger.model_schedule_trigger import (
    ModelScheduleRunEvent,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.ports import (
    ProtocolFloorStateStore,
)
from omnimarket.nodes.node_floor_fill_scheduled_effect.models import (
    ModelFloorFillScheduleOverlay,
)

NODE_NAME = "node_floor_fill_scheduled_effect"


class HandlerFloorFillScheduled:
    """Gate on the schedule, build the fill on its profile, run one tick, return the run event."""

    def __init__(
        self,
        *,
        gate: ScheduleGate | None = None,
        build_handler: Callable[[Any], Any] | None = None,
        environ: Mapping[str, str] | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        store: ProtocolFloorStateStore | None = None,
        overlay_store: ProtocolOverlayStore | None = None,
    ) -> None:
        self._gate = gate or ScheduleGate(
            NODE_NAME, model=ModelFloorFillScheduleOverlay, environ=environ
        )
        self._build_handler = build_handler
        self._environ = environ
        self._clock = clock
        self._store = store
        self._overlay_store = overlay_store
        # The runtime builds this handler from its contract with the bus alone, so with no store given it resolves the
        # one its declared settings source names on the first due tick (OMN-26638).
        self._declared_store_resolved = False
        self._refusals = ScheduledOverlayRefusalLatch(NODE_NAME)

    @property
    def overlay_store(self) -> ProtocolOverlayStore | None:
        """The settings store this handler was constructed with; the fill overlay is read through it when given."""
        return self._overlay_store

    def _declared_overlay_store(self) -> ProtocolOverlayStore | None:
        """The injected store, else the one the declared settings source names, built once (the auto-wired path)."""
        if self._overlay_store is None and not self._declared_store_resolved:
            self._declared_store_resolved = True
            self._overlay_store = resolve_declared_overlay_store(self._environ or {})
        return self._overlay_store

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

    def handle(self, request: ModelRuntimeTick) -> ModelScheduleRunEvent | None:
        try:
            overlay = self._gate.declaration()
            if not isinstance(overlay, ModelFloorFillScheduleOverlay):
                raise NodeOverlayNotFoundError(
                    f"{NODE_NAME}: the overlay is not a fill schedule overlay"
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
            overlay_store = self._declared_overlay_store()
        except Exception as exc:  # a declared source that cannot be built is one fact: no store to read
            return self._event(
                request,
                "failed",
                f"the declared settings source could not be built ({type(exc).__name__}); no tick ran",
            )
        try:
            outcome = run_floor_fill_tick(
                fill_overlay_id=overlay.fill_overlay_id,
                profile=overlay.profile,
                environ=self._environ,
                build_handler=self._build_handler,
                store=self._store,
                overlay_reader=(
                    StoreOverlayReader(overlay_store)
                    if overlay_store is not None
                    else None
                ),
            )
        except NodeOverlayError:
            return self._event(
                request,
                "failed",
                f"the fill overlay {overlay.fill_overlay_id} could not be read",
            )
        except FloorFillStoreDsnUnsetError as exc:
            return self._event(
                request,
                "failed",
                f"UNKNOWN fill-state:store-dsn-unset:{exc.variable}",
            )
        except FloorFillProfileUnboundError:
            return self._event(
                request,
                "failed",
                f"the {overlay.profile} profile is not bound in the runtime yet",
            )
        source = " (settings source: store)" if overlay_store is not None else ""
        return self._event(
            request,
            "completed" if outcome.exit_code == 0 else "failed",
            f"{outcome.first_line}{source}",
        )


__all__: list[str] = ["HandlerFloorFillScheduled"]
