# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One fill tick for the scheduled job: read the fill overlay, build the fill on its profile, run a tick.

The scheduled job node reaches the floor fill orchestrator through this shared module,
so no node imports another node's model package.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any, NamedTuple

from omnibase_core.utils.util_run_coro_sync import run_coro_sync

from omnimarket.handlers.node_overlay_reader import (
    NodeOverlayError,
    load_structured_overlay,
    resolve_setting,
)
from omnimarket.handlers.overlay_store.reader_store import StoreOverlayReader
from omnimarket.nodes.node_floor_fill_alarm_effect.container.container_live import (
    store_payload_loader,
)
from omnimarket.nodes.node_floor_fill_orchestrator.container.container_inmemory import (
    build_inmemory_handler,
)
from omnimarket.nodes.node_floor_fill_orchestrator.container.container_live import (
    build_live_handler_factory,
    build_live_store,
)
from omnimarket.nodes.node_floor_fill_orchestrator.models import (
    EnumFloorFillCommand,
    ModelFloorFillCommandRequest,
)
from omnimarket.nodes.node_floor_fill_orchestrator.models.model_floor_fill_overlay_document import (
    ModelFloorFillOverlayDocument,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.ports import (
    ProtocolFloorStateStore,
)
from omnimarket.nodes.node_floor_fill_orchestrator.runtime_floor_fill_orchestrator import (
    run_configured_alarm_after_tick,
)


class FloorFillProfileUnboundError(Exception):
    """The overlay names a profile the runtime does not bind yet."""


class FloorFillStoreDsnUnsetError(Exception):
    """The live profile's store DSN variable is unset; ``variable`` is its name, never its value."""

    def __init__(self, variable: str) -> None:
        super().__init__(variable)
        self.variable = variable


class ModelFloorFillTickOutcome(NamedTuple):
    """The exit code and the first stdout line of one fill tick."""

    exit_code: int
    first_line: str


def run_floor_fill_tick(
    *,
    fill_overlay_id: str,
    profile: str,
    environ: Mapping[str, str] | None,
    build_handler: Callable[[Any], Any] | None = None,
    store: ProtocolFloorStateStore | None = None,
    overlay_reader: StoreOverlayReader | None = None,
) -> ModelFloorFillTickOutcome:
    """Read the fill overlay and run one tick; raises ``NodeOverlayError`` when it cannot be read.

    With ``overlay_reader`` (built over the injected settings store) the overlay is read from the store and never
    from a file; without one the files are read as before, until the cutover removes that path.
    """
    if overlay_reader is not None:
        document = run_coro_sync(
            overlay_reader.read_model(fill_overlay_id, ModelFloorFillOverlayDocument)
        )
    else:
        document = load_structured_overlay(
            fill_overlay_id, ModelFloorFillOverlayDocument, environ
        )
    config = document.floor_fill
    alarm = document.floor_fill_alarm
    build = build_handler
    if build is None:
        if profile == "inmemory":
            build = build_inmemory_handler
        elif profile == "live":
            live = document.floor_fill_live
            try:
                dsn = resolve_setting(
                    "node_floor_fill_scheduled_effect",
                    "store_dsn",
                    fields=frozenset(),
                    env_vars=(live.store_dsn_env,),
                    environ=environ,
                )
            except NodeOverlayError:
                raise FloorFillStoreDsnUnsetError(live.store_dsn_env) from None
            if alarm is not None and store is None:
                store = build_live_store(live, dsn=dsn)
            build = build_live_handler_factory(live, dsn=dsn, store=store)
        else:
            raise FloorFillProfileUnboundError(profile)
    result = build(config).handle(
        ModelFloorFillCommandRequest(
            command=EnumFloorFillCommand.TICK, key=None, host_id=config.host_id
        )
    )
    first_line = result.stdout.splitlines()[0] if result.stdout else ""
    if (
        profile == "live"
        and alarm is not None
        and store is not None
        and not result.timed_out
    ):
        checked = run_configured_alarm_after_tick(
            result, alarm, load_payload=store_payload_loader(store)
        )
        if result.exit_code == 0 and checked.exit_code != 0:
            first_line = checked.stdout.splitlines()[-1]
        result = checked
    return ModelFloorFillTickOutcome(result.exit_code, first_line)


__all__: list[str] = [
    "FloorFillProfileUnboundError",
    "FloorFillStoreDsnUnsetError",
    "ModelFloorFillTickOutcome",
    "run_floor_fill_tick",
]
