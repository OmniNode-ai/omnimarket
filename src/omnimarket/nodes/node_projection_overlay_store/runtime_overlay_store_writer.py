# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The settings store's writer as a process of its own, for an environment whose readers query a store the table does not fill.

It is the projection's runner over its own consumer, with two duties a runtime member does not have. The settings store it
is given may hold records the table never saw, because that store was filled before a writer ran beside it. Such a record is
adopted: it enters the table under the revision and digest it already has, so a set is judged against what the readers read.
And it publishes every record it holds at its start and at the interval the contract names, because a set reads its base from
the snapshot topic and a broker with a short retention forgets a record nobody renews.

A process that names no settings store refuses to start: a set it answered as committed would reach no reader.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Mapping, Sequence
from typing import Any, cast

from omnibase_spi.protocols.storage import ProtocolOverlayStore
from pydantic import ValidationError

from omnimarket.handlers.handler_packaged_contract_loader import (
    load_packaged_contract_section,
)
from omnimarket.handlers.overlay_store.store_backend_registry import (
    StoreWiringRefusedError,
)
from omnimarket.handlers.overlay_store.store_postgres import PostgresOverlayStore
from omnimarket.handlers.overlay_store.store_wiring import KIND_INPUT
from omnimarket.models.overlay_store import (
    ModelOverlayStoreRecord,
    ModelOverlayStoreWrite,
)
from omnimarket.nodes.node_projection_overlay_store.handlers.handler_overlay_store_projection import (
    HandlerOverlayStoreProjectionRunner,
)

logger = logging.getLogger(__name__)

_SETTER_NODE = "node_overlay_setting_set_effect"
_STORE_TABLE = "overlay_store"


def _setter_rows() -> list[dict[str, Any]]:
    return cast(
        "list[dict[str, Any]]",
        load_packaged_contract_section(_SETTER_NODE, "settable_settings"),
    )


def declared_overlay_ids() -> tuple[str, ...]:
    """The id of every node a set may name, each once, from the settable settings the setter's contract declares.
    A family row names no one id; see ``declared_overlay_families``."""
    return tuple(
        dict.fromkeys(
            row["overlay_id"] for row in _setter_rows() if not row.get("family")
        )
    )


def declared_overlay_families() -> tuple[str, ...]:
    """The id prefix of every family row the setter's contract declares."""
    return tuple(
        dict.fromkeys(row["overlay_id"] for row in _setter_rows() if row.get("family"))
    )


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
        self._families = declared_overlay_families() if overlay_ids is None else ()
        self._assert_every_s = float(self._contract["writer"]["assert_held_every_s"])
        # One record at a time: a renewal that read revision N must not be published after a set committed N + 1.
        self._one_at_a_time = asyncio.Lock()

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

    async def _adopt(self, table: Any, overlay_id: str) -> None:
        held = await self._settings_store().read_current(overlay_id)
        if held is None:
            return
        try:
            record = ModelOverlayStoreRecord.model_validate(
                {
                    k: v
                    for k, v in held.items()
                    if k in ModelOverlayStoreRecord.model_fields
                }
            )
        except ValidationError as exc:
            # The fields and the kinds of fault only: a record's values are not for a log.
            faults = sorted(
                f"{'.'.join(str(p) for p in e['loc']) or 'record'}:{e['type']}"
                for e in exc.errors(include_input=False, include_context=False)
            )
            logger.error("overlay-store: %s not adopted: %s", overlay_id, faults)
            return
        if await table.adopt_version(record):
            logger.info(
                "overlay-store: adopted %s revision=%d digest=%s",
                overlay_id,
                record.revision,
                record.digest[:12],
            )

    async def _deliver(self, store: Any, write: ModelOverlayStoreWrite) -> None:
        async with self._one_at_a_time:
            await self._adopt(store, write.overlay_id)
            await super()._deliver(store, write)

    async def assert_held(self) -> int:
        """Adopt, then publish the current record of every declared overlay the table holds; the count published."""
        publish = await self.get_keyed_publish_fn()
        if publish is None:
            raise RuntimeError("no Kafka producer available to publish")
        table, published = self._table(), 0
        overlay_ids = list(self._overlay_ids)
        for prefix in self._families:
            # The members of a family are whatever the table holds under its prefix.
            overlay_ids += await table.read_ids_under(prefix)
        for overlay_id in overlay_ids:
            async with self._one_at_a_time:
                await self._adopt(table, overlay_id)
                current: Mapping[str, Any] | None = await table.read_current(overlay_id)
                if current is not None:
                    await self._publish_snapshot(publish, current)
                    published += 1
        logger.info("overlay-store: published %d held records", published)
        return published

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
