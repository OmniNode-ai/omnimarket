# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read and conditionally write the fill's work-queue rows for a caller that holds no store address (OMN-25590).

The store is obtained when a request arrives, from the fill's settings in the settings store this runtime reads: the
``floor_fill_live`` section names the table and the variable that carries its address. A runtime that lacks either
refuses that request by name and not its own start.
"""

from __future__ import annotations

from collections.abc import Callable

from omnimarket.handlers.overlay_store import declared_source
from omnimarket.handlers.overlay_store.customer_path_settings import load_store_setting
from omnimarket.handlers.overlay_store.overlay_errors import NodeOverlayError
from omnimarket.handlers.process_environment import process_environment
from omnimarket.models.floor_fill_queue_rows import (
    ModelFloorFillQueueRowsRequest,
    ModelFloorFillQueueRowsResult,
    ModelFloorFillStoreRecord,
    ModelQueueRow,
)
from omnimarket.nodes.node_floor_fill_orchestrator.container.container_live import (
    build_live_store,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.ports import (
    FloorFillUnreadableError,
    ProtocolFloorStateBulkReader,
    ProtocolFloorStateStore,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.store import (
    InMemoryFloorStateStore,
)
from omnimarket.work_ledger_bus.bus import node_contract

NODE = "node_floor_fill_queue_rows_effect"


class HandlerFloorFillQueueRows:
    """One read of named rows, or one conditional row write, on the runtime's store."""

    def __init__(self) -> None:
        #: Opens the store for one request. A chain scenario binds an in-memory one.
        self.open_store: Callable[[], ProtocolFloorStateStore] = self._live_store

    def handle(
        self, request: ModelFloorFillQueueRowsRequest
    ) -> ModelFloorFillQueueRowsResult:
        try:
            store = self.open_store()
            if (write := request.write) is not None:
                landed = store.compare_and_set(
                    write.key,
                    write.expected_version,
                    write.new_version,
                    write.payload,
                )
                return ModelFloorFillQueueRowsResult(
                    request_id=request.request_id, written=int(landed)
                )
            keys = request.read_keys
            if isinstance(store, ProtocolFloorStateBulkReader):
                found = dict(store.load_many(keys))
            else:
                found = {key: store.load(key) for key in keys}
        except FloorFillUnreadableError as exc:
            return ModelFloorFillQueueRowsResult(
                request_id=request.request_id, error=str(exc)
            )
        rows = tuple(
            ModelQueueRow(key=key, payload=read.payload, version=read.version)
            for key in keys
            if (read := found.get(key)) is not None and read.payload is not None
        )
        return ModelFloorFillQueueRowsResult(request_id=request.request_id, rows=rows)

    def _live_store(self) -> ProtocolFloorStateStore:
        """The store the fill's settings name, or the refusal by name."""
        environ = process_environment()
        contract = node_contract(NODE)
        try:
            settings_store, _ = declared_source.resolve_declared_or_lane_store(
                str(contract["store_settings_overlay"]), environ
            )
            live = load_store_setting(
                str(contract["store_settings_overlay"]),
                ModelFloorFillStoreRecord,
                environ,
                store=settings_store,
            ).floor_fill_live
        except NodeOverlayError as exc:
            raise FloorFillUnreadableError(f"store-settings-unreadable:{exc}") from exc
        dsn = environ.get(live.store_dsn_env, "").strip()
        if not dsn:
            raise FloorFillUnreadableError(f"store-dsn-unset:{live.store_dsn_env}")
        return build_live_store(live, dsn=dsn)


def scenario_store(_context: object) -> Callable[[], ProtocolFloorStateStore]:
    """The store opener the contract's chain scenarios bind: one empty in-memory store."""
    store = InMemoryFloorStateStore()
    return lambda: store


def unreachable_scenario_store(
    _context: object,
) -> Callable[[], ProtocolFloorStateStore]:
    """The same opener when the store cannot be reached."""

    def refuse() -> ProtocolFloorStateStore:
        raise FloorFillUnreadableError("store-unreachable:scenario")

    return refuse


__all__: list[str] = [
    "HandlerFloorFillQueueRows",
    "scenario_store",
    "unreachable_scenario_store",
]
