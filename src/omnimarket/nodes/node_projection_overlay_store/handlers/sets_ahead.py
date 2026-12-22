# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The sets that stand in the writer's topic behind other records, read ahead so a set never waits for loads.

The runtime hands the writer one record at a time in log order. A person or a lane waits for the answer to a set and nobody
waits for a load, so while a load is delivered the writer looks at what stands behind it and applies the sets first, in their
order. A set of an overlay follows the newest load of the same overlay that was queued before it, because that load may be what
its revision is judged against. Nothing is taken off the log: when the runtime delivers a set that was applied, the store knows
its write id and answers it again.
"""

from __future__ import annotations

import json
from collections.abc import Callable

from pydantic import ValidationError

from omnimarket.models.model_bus_record import ModelBusPosition, ModelBusRecord
from omnimarket.models.overlay_store import ModelOverlayStoreWrite
from omnimarket.projection.runner import MessageMeta
from omnimarket.protocols.protocol_bus_record_reader import ProtocolBusRecordReader

_POLL_RECORDS = 200


class SetsAhead:
    """Reads each record behind the delivered one once, and holds the newest load of each overlay it passed."""

    def __init__(
        self,
        reader_factory: Callable[[], ProtocolBusRecordReader] | None,
        topic: str,
        every_s: float,
        monotonic: Callable[[], float],
    ) -> None:
        self._reader_factory = reader_factory
        self._topic = topic
        self._every_s = every_s
        self._monotonic = monotonic
        self._looked_at: float | None = None
        self._next = 0
        self._loads: dict[str, tuple[int, ModelOverlayStoreWrite]] = {}

    async def behind(self, meta: MessageMeta) -> list[ModelOverlayStoreWrite]:
        """What to apply before the next delivery: the sets behind ``meta``, each after its own overlay's queued load."""
        now = self._monotonic()
        if self._looked_at is not None and now - self._looked_at < self._every_s:
            return []
        if self._reader_factory is None:
            return []
        reader = self._reader_factory()
        self._looked_at = now
        if meta.offset + 1 > self._next:
            self._next = meta.offset + 1
        self._loads = {k: v for k, v in self._loads.items() if v[0] > meta.offset}
        start = ModelBusPosition(
            topic=self._topic, partition=meta.partition, offset=self._next
        )
        due: list[ModelOverlayStoreWrite] = []
        async with reader.open((self._topic,), (start,)) as session:
            while records := await session.poll(max_records=_POLL_RECORDS, wait_s=0):
                for record in records:
                    self._next = record.offset + 1
                    self._sort(record, due)
        return due

    def _sort(self, record: ModelBusRecord, due: list[ModelOverlayStoreWrite]) -> None:
        try:
            write = ModelOverlayStoreWrite.model_validate(json.loads(record.value))
        except (ValueError, ValidationError):
            return  # refused, and dead-lettered, when the runtime delivers it
        if write.write_id is None:
            self._loads[write.overlay_id] = (record.offset, write)
            return
        if (load := self._loads.pop(write.overlay_id, None)) is not None:
            due.append(load[1])
        due.append(write)


__all__ = ["SetsAhead"]
