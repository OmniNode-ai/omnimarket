# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Each table's limit, read from the settings store this process declares, and nowhere else (OMN-28366)."""

from __future__ import annotations

import asyncio

from omnimarket.handlers.overlay_store import declared_source
from omnimarket.handlers.overlay_store.reader_store import (
    OverlayAbsentFromStoreError,
    StoreOverlayReader,
)
from omnimarket.nodes.node_retention_cleanup.models.model_retention_cleanup_overlay import (
    ModelRetentionCleanupOverlay,
)
from omnimarket.nodes.node_retention_cleanup.models.model_table_limit import (
    ModelTableLimit,
)

OVERLAY_ID = "node_retention_cleanup"


class TableLimitsUnreadableError(RuntimeError):
    """The limits could not be read: nothing may be removed and the run says why."""


def read_table_limits() -> dict[str, ModelTableLimit]:
    """The limits the store holds; empty when it answers and holds none.

    Raises when the process declares no settings store. A store that does not answer and a record that does not
    validate raise from the read itself. Called from the run's own thread, never from the runtime's event loop.
    """
    store, _env = declared_source.resolve_process_overlay_store()
    if store is None:
        raise TableLimitsUnreadableError("this process declares no settings store")
    try:
        overlay = asyncio.run(
            StoreOverlayReader(store).read_model(
                OVERLAY_ID, ModelRetentionCleanupOverlay
            )
        )
    except OverlayAbsentFromStoreError:
        return {}
    return overlay.table_limits
