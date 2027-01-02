# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The settings store's writer as a process of its own, for an environment whose readers query a store the table does not fill.

It is the projection's runner over its own consumer, with duties a runtime member does not have. The settings store it
is given may hold records the table never saw, because that store was filled before a writer ran beside it. Such a record is
adopted: it enters the table under the revision and digest it already has, so a set is judged against what the readers read.
It publishes every record held at its start and then on a timer of its own, where the runtime member does it on a delivery.

A process that names no settings store refuses to start: a set it answered as committed would reach no reader.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Sequence
from typing import Any, cast

from omnibase_spi.protocols.storage import ProtocolOverlayStore

from omnimarket.handlers.handler_packaged_contract_loader import (
    load_packaged_contract_section,
)
from omnimarket.handlers.overlay_store.store_backend_registry import (
    StoreWiringRefusedError,
)
from omnimarket.handlers.overlay_store.store_postgres import PostgresOverlayStore
from omnimarket.handlers.overlay_store.store_wiring import KIND_INPUT
from omnimarket.models.overlay_store import (
    ModelOverlayStoreWrite,
)
from omnimarket.nodes.node_projection_overlay_store.handlers.handler_overlay_store_projection import (
    HandlerOverlayStoreProjectionRunner,
)

logger = logging.getLogger(__name__)

_SETTER_NODE = "node_overlay_setting_set_effect"
_STORE_TABLE = "overlay_store"


def declared_overlay_ids() -> tuple[str, ...]:
    """The id of every node a set may name, each once, from the settable settings the setter's contract declares."""
    rows = cast(
        "list[dict[str, str]]",
        load_packaged_contract_section(_SETTER_NODE, "settable_settings"),
    )
    return tuple(dict.fromkeys(row["overlay_id"] for row in rows))


class OverlayStoreWriterProcess(HandlerOverlayStoreProjectionRunner):
    """The projection's runner, which adopts what the settings store holds ahead of the table and renews what it holds."""

    def __init__(
        self, *, overlay_ids: Sequence[str] | None = None, **runner: Any
    ) -> None:
        super().__init__(**runner)
        self._standalone_db_tables = tuple(self._contract["db_io"]["db_tables"])
        self._overlay_ids = (
            declared_overlay_ids() if overlay_ids is None else tuple(overlay_ids)
        )

    def _settings_store(self) -> ProtocolOverlayStore:
        store = self._mirror_store_factory()
        if store is None:
            raise StoreWiringRefusedError(
                f"the bootstrap input {KIND_INPUT} is missing"
            )
        return store

    def _table(self) -> Any:
        make_store = self._store_factory or PostgresOverlayStore
        return make_store(self.db_for(_STORE_TABLE, operation="write").pool)

    async def _deliver(self, store: Any, write: ModelOverlayStoreWrite) -> None:
        async with self._one_at_a_time:
            await self._adopt(store, write.overlay_id)
            await super()._deliver(store, write)

    async def _renew_when_due(self, table: Any) -> None:
        """The process renews on its own timer, not on a delivery."""
        return

    async def _held_ids(self, table: Any) -> tuple[str, ...]:
        """Each declared one as well: the settings store may hold a record the table never saw."""
        held = await super()._held_ids(table)
        return tuple(dict.fromkeys((*self._overlay_ids, *held)))

    async def assert_held(self, table: Any = None) -> int:
        """Adopt, then publish the current record of every overlay held; the count published."""
        return await super().assert_held(self._table() if table is None else table)

    async def _connect_standalone_databases(self) -> None:
        self._settings_store()
        await super()._connect_standalone_databases()
        await self.assert_held()

    async def _renew(self) -> None:
        while True:
            await asyncio.sleep(self._assert_every_s)
            try:
                await self.assert_held()
            except Exception as exc:
                # The next interval tries again; the consumer beside this keeps answering sets.
                logger.warning("overlay-store: renewal failed: %s", type(exc).__name__)

    async def run(self) -> None:
        renewal = asyncio.create_task(self._renew())
        try:
            await super().run()
        finally:
            renewal.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await renewal


def main() -> int:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s"
    )
    asyncio.run(OverlayStoreWriterProcess().run())
    return 0


__all__ = ["OverlayStoreWriterProcess", "declared_overlay_ids", "main"]
