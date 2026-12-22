# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The host-side store that reads the snapshot topic to its end offset (OMN-28081).

A listen of a fixed length ends before the log does on a topic that keeps every version: a newly set value then never
reaches the host, and nothing says so. This store reads by offset, with no consumer group, up to the ends the topic had
when the read opened. It keeps what it has folded (the newest record of each overlay) and the offsets it folded it from
in one cursor file, so the next read takes only the records published since, and a read that runs out of budget part way
continues where it stopped. A read that does not reach the end raises: what the topic holds beyond it is unknown.

Readers of one host that share a cursor file take turns at it (``host_read_turn``), and a reader whose question was already
answered by the read before it takes the copy as it stands.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
from collections.abc import Callable, Mapping
from datetime import datetime
from pathlib import Path
from typing import Any, cast

from omnibase_core.types import JsonType

from omnimarket.handlers.overlay_store.host_read_turn import host_read_turn
from omnimarket.handlers.overlay_store.overlay_errors import OverlayStoreReadOnlyError
from omnimarket.handlers.overlay_store.snapshot_root import write_atomic
from omnimarket.models.model_bus_record import ModelBusPosition, ModelBusRecord
from omnimarket.models.overlay_store import ModelOverlayTopicCursor
from omnimarket.protocols.protocol_bus_record_reader import ProtocolBusRecordReader

OpenBus = Callable[[], Any]

# A poll that fails drops what it had gathered, so progress is kept at this grain.
_POLL_RECORDS = 100


class OverlayStoreEndNotReachedError(RuntimeError):
    """The snapshot topic was not read to its end, so the store's newest revision is unknown."""


class BusEndOffsetOverlayStore:
    """Reads the snapshot topic to its end; a host never writes the store."""

    #: The fold holds every overlay the topic holds, so no record means the store holds none.
    resumes = False

    def __init__(
        self,
        *,
        open_bus: OpenBus,
        reader_of: Callable[[Any], ProtocolBusRecordReader],
        topic: str,
        cursor_path: Path,
        source: str,
        budget_s: float,
    ) -> None:
        self._open_bus = open_bus
        self._reader_of = reader_of
        self._topic = topic
        self._cursor_path = cursor_path
        # Names the broker the offsets belong to: a cursor of another broker is not continued.
        self._source = source
        self._budget_s = budget_s
        self._records: dict[str, dict[str, JsonType]] = {}
        self._read = False
        self._failure: str | None = None
        self.delivered = 0

    async def write_version(self, record: Mapping[str, JsonType]) -> bool:
        raise OverlayStoreReadOnlyError(
            f"a host writes no version of {record.get('overlay_id')}: "
            "the loader publishes and the projection stores"
        )

    async def read_current(self, overlay_id: str) -> Mapping[str, JsonType] | None:
        if not self._read:
            await self._read_to_end()
            self._read = True
        # One failed read answers every overlay: each would otherwise spend the whole budget again.
        if self._failure is not None:
            raise OverlayStoreEndNotReachedError(self._failure)
        return self._records.get(overlay_id)

    async def refresh(self) -> None:
        """The next read takes the records published since."""
        self._read = False

    async def read_all(self) -> Mapping[str, dict[str, JsonType]]:
        """The newest record of every overlay the topic holds."""
        await self.read_current("")
        return self._records

    async def _read_to_end(self) -> None:
        self._failure = None
        asked_at = time.time()
        try:
            async with asyncio.timeout(self._budget_s):
                async with host_read_turn(self._cursor_path, self._source) as turn:
                    if turn.answers(asked_at) and self._take_copy():
                        return
                    opened_at = time.time()
                    await self._read_log()
                    turn.completed(opened_at)
        except Exception as exc:  # any failure to reach the end is one fact
            self._failure = (
                f"{self._topic} was not read to its end within {self._budget_s:g}s: "
                f"{type(exc).__name__}: {exc}"
            )

    def _take_copy(self) -> bool:
        cursor = self._load()
        self._records = cast("dict[str, dict[str, JsonType]]", dict(cursor.records))
        return bool(cursor.positions)

    async def _read_log(self) -> None:
        cursor = self._load()
        self._records = cast("dict[str, dict[str, JsonType]]", dict(cursor.records))
        positions = {(p.topic, p.partition): p.offset for p in cursor.positions}
        try:
            async with self._open_bus() as bus:
                start = tuple(
                    ModelBusPosition(topic=t, partition=n, offset=at)
                    for (t, n), at in positions.items()
                )
                async with self._reader_of(bus).open((self._topic,), start) as session:
                    while records := await session.poll(
                        max_records=_POLL_RECORDS, wait_s=0
                    ):
                        for item in records:
                            self._fold(item)
                            positions[(item.topic, item.partition)] = item.offset + 1
                            self.delivered += 1
        finally:
            self._save(positions)

    def _fold(self, item: ModelBusRecord) -> None:
        try:
            record = json.loads(item.value.decode("utf-8"))
            overlay_id = str(record["overlay_id"])
            loaded_at = datetime.fromisoformat(str(record["loaded_at"]))
        except (ValueError, KeyError, TypeError):
            return
        held = self._records.get(overlay_id)
        if (
            held is None
            or _revision(record) > _revision(held)
            or loaded_at >= datetime.fromisoformat(str(held["loaded_at"]))
        ):
            self._records[overlay_id] = cast("dict[str, JsonType]", record)

    def _load(self) -> ModelOverlayTopicCursor:
        """The cursor held, or an empty one (a whole read) when there is none that can be continued."""
        empty = ModelOverlayTopicCursor(source=self._source)
        try:
            held = ModelOverlayTopicCursor.model_validate_json(
                self._cursor_path.read_bytes()
            )
        except (OSError, ValueError):
            return empty
        return held if held.source == self._source else empty

    def _save(self, positions: Mapping[tuple[str, int], int]) -> None:
        cursor = ModelOverlayTopicCursor(
            source=self._source,
            positions=tuple(
                ModelBusPosition(topic=t, partition=n, offset=at)
                for (t, n), at in sorted(positions.items())
            ),
            records=self._records,
        )
        # A host that can keep no copy has still read the log: its next read takes the whole of it again.
        with contextlib.suppress(OSError):
            write_atomic(self._cursor_path, cursor.model_dump_json().encode("utf-8"))


def _revision(record: Mapping[str, Any]) -> int:
    value = record.get("revision")
    return value if isinstance(value, int) else 0


__all__ = ["BusEndOffsetOverlayStore", "OpenBus", "OverlayStoreEndNotReachedError"]
