# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read and conditionally write the fill's work-queue rows for a caller that holds no store address (OMN-25590).

The runtime registers the store in its container; it is resolved when a request arrives, so a runtime that registers
none fails that request and not its own start.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from omnimarket.models.floor_fill_queue_rows import (
    ModelFloorFillQueueRowsRequest,
    ModelFloorFillQueueRowsResult,
    ModelQueueRow,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.ports import (
    FloorFillUnreadableError,
    ProtocolFloorStateBulkReader,
    ProtocolFloorStateStore,
)

if TYPE_CHECKING:
    from omnibase_core.container import ModelONEXContainer

# A Protocol is the container's service key; it is never instantiated here.
STORE_PROTOCOL: type[Any] = ProtocolFloorStateStore


class HandlerFloorFillQueueRows:
    """One read of named rows, or one conditional row write, on the runtime's store."""

    def __init__(self, container: ModelONEXContainer) -> None:
        self._container = container

    def handle(
        self, request: ModelFloorFillQueueRowsRequest
    ) -> ModelFloorFillQueueRowsResult:
        store: ProtocolFloorStateStore = self._container.get_service(STORE_PROTOCOL)
        try:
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


__all__: list[str] = ["HandlerFloorFillQueueRows"]
