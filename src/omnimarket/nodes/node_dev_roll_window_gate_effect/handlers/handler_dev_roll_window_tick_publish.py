# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Runtime-facing tick handler of node_dev_roll_window_gate_effect (OMN-26501).

``HandlerDevRollWindowTick`` returns what one tick produced as a ``Sequence[BaseModel]``: the commands the
decision released, the decision, an abandoned-roll record, a held-age alarm. The runtime of omnibase_infra now publishes a bare
sequence unconditionally (its ``ONEX_MULTI_EVENT_PUBLISH_SEAM`` switch is gone); before that, with the switch off
the sequence was dropped with ``output_events=[]`` and status SUCCESS. Every
released command was marked released in the gate's own state and published to nobody, so the agent never saw
the roll and the gate held every later command until ``roll_completion_deadline_seconds`` abandoned it, then
released the next batch into the same drop: an hour of held commands per roll on dev.

The one return both runtimes publish, whatever the seam, is a single bare model (the runtime of omnibase_infra
publishes ``ModelHandlerOutput.events`` too, but the in-process dispatch of omnibase_core refuses that type, so
it cannot be the shared shape). This handler is the contract's tick handler: it runs the decision handler and hands
the runtime one event per tick, in the order the decision produced them.

The events of one tick wait in an outbox kept in the gate's durable state. The decision handler saves its own
state (held emptied, roll recorded) before it returns, and this handler saves the outbox straight after, so a
restart between ticks keeps the events still to publish; the next ticks drain the outbox before the decision
handler runs again. The agent folds the queued prefix of released commands into one roll as it did when they
arrived together.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from datetime import datetime

from omnibase_infra.runtime.models.model_runtime_tick import ModelRuntimeTick
from pydantic import BaseModel

from omnimarket.handlers.node_overlay_reader import NodeOverlayNotFoundError
from omnimarket.nodes.node_dev_roll_window_gate_effect.handlers.gate_context import (
    DevRollGateContext,
)
from omnimarket.nodes.node_dev_roll_window_gate_effect.handlers.roll_tick_decision import (
    HandlerDevRollWindowTick,
)
from omnimarket.nodes.node_dev_roll_window_gate_effect.models import (
    ModelDevRollGateDecision,
    ModelDevRollWindowGatePolicy,
)
from omnimarket.nodes.node_dev_roll_window_gate_effect.protocols import (
    ProtocolDevRollGateStore,
)

logger = logging.getLogger(__name__)

DECISION_LOG_MARKER = "dev-roll-window-decision"


def _log_tick(
    request: ModelRuntimeTick,
    outcome: str,
    event: BaseModel | None,
    queued: int,
    produced: tuple[BaseModel, ...] = (),
) -> None:
    """One INFO line per tick (OMN-26953): what the gate decided, so a dev runtime log shows it ran.

    ``outcome`` is ``no_overlay`` (no gate overlay installed), ``outbox`` (a queued event was
    published), ``decision`` (the decision handler produced events) or ``idle`` (nothing held,
    nothing to publish). The decision event of the tick, wherever it sits in what the tick
    produced, adds its action, reason and counts.
    """
    decision = next(
        (m for m in (event, *produced) if isinstance(m, ModelDevRollGateDecision)), None
    )
    logger.info(
        "%s tick_id=%s outcome=%s published=%s action=%s hold_reason=%s held_count=%s "
        "released_count=%s queued_after=%s",
        DECISION_LOG_MARKER,
        request.tick_id,
        outcome,
        type(event).__name__ if event is not None else None,
        decision.action if decision else None,
        decision.hold_reason if decision else None,
        decision.held_count if decision else None,
        decision.released_count if decision else None,
        queued,
    )


class HandlerDevRollWindowTickPublish:
    """``handle(ModelRuntimeTick) -> None | BaseModel``: one event of the gate's tick, in a shape the runtime publishes."""

    def __init__(
        self,
        store: ProtocolDevRollGateStore | None = None,
        *,
        policy: ModelDevRollWindowGatePolicy | None = None,
        environ: Mapping[str, str] | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._context = DevRollGateContext(
            store, policy=policy, environ=environ, clock=clock
        )
        self._tick = HandlerDevRollWindowTick(
            store, policy=policy, environ=environ, clock=clock
        )

    def handle(self, request: ModelRuntimeTick) -> BaseModel | None:
        try:
            store = self._context.store()
        except NodeOverlayNotFoundError:
            _log_tick(request, "no_overlay", None, 0)
            return (
                None  # no gate overlay installed: nothing released, nothing to publish
            )
        state = store.load()
        if state.outbox:
            head, *waiting = state.outbox
            store.save(state.model_copy(update={"outbox": tuple(waiting)}))
            _log_tick(request, "outbox", head, len(waiting))
            return head
        produced = tuple(self._tick.handle(request) or ())
        if not produced:
            _log_tick(request, "idle", None, 0)
            return None
        first, *rest = produced
        if rest:  # a tick of one event (a hold) leaves nothing to queue: no write per idle tick
            store.save(store.load().model_copy(update={"outbox": tuple(rest)}))
        _log_tick(request, "decision", first, len(rest), produced)
        return first
