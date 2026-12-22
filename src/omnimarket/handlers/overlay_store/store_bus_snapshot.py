# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The host-side store: the snapshot topic the projection publishes after it commits.

Nothing but a runtime connects to a database (operator ruling 2026-08-09), so a host reads the
projection from the bus. One instance listens for one window and keeps the newest record of each overlay,
and answers every read from that fold. A broker that cannot be reached raises.

Under a fresh consumer group (``group_id`` None) the window starts at the earliest retained offset, so a window that
ends before the log does answers with a frozen past: the topic keeps every version, and a slow link read 2,534 of
5,309 records in a 20 s window and never reached the newest (measured 2026-11-18, OMN-25529). Under a stable
``group_id`` the broker holds the group's position, so a window that ends early resumes at the next tick and the
fold holds the records published since the last one: a window with no record of an overlay then means nothing new,
and ``resumes`` says so to the reader, which keeps its snapshot as it stands.

A reader that knows the revision overlays main has reached (the clone it sits in names it) asks ``read_through``: when
the first window's record is not of that revision, a stable group keeps listening from its position for as many more
windows as a tick may spend while each delivers records, so a link that takes a few records per window reaches the
record of main in the tick and not one tick per window (OMN-26432).

A window that is a fixed length still ends before the log does on a host whose link is slower than the lab's: under launchd the
landing controller's window delivered 9,592 of 11,897 records and read the goal's ticket rule at revision 26 while the store held
revision 28 (OMN-27098). A reader that sets ``idle_stop_s`` listens until no record has arrived for that long, so a replay that is
still delivering is read to its end, and ``max_window_s`` bounds the whole listen; a reader that sets neither listens one
``window_s`` as before.

A quiet spell is not the end of the log: the broker can pause a replay for longer than ``idle_stop_s`` part way through, and a
read that stopped there answered revision 33 of the goal's ticket rule while the store held 56 (one of ten reads, measured
2026-12-15, OMN-24028). The loader asserts every overlay each cycle, so the end of the topic holds records minutes old. A
reader that sets ``tail_max_age_s`` takes a quiet spell as the end only once the newest record it has been delivered was loaded
within that many seconds; before that it listens on, still bounded by ``max_window_s``.

That replay is the last resort. It hands the records over one at a time: 22,413 records took 117 s, and the same topic read
by position took 4.4 s, or 0.08 s from where the host's last read had ended (measured 2026-12-22, OMN-24028). So a reader
with no group of its own reads by position to the log's end, through the one copy all readers of the host share, and
replays only on a bus that cannot be read by position. A read that does not reach the end raises.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import inspect
import json
import os
import tempfile
import uuid
from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from omnibase_core.types import JsonType

from omnimarket.handlers.container.container_bus_record_reader import log_reader_of
from omnimarket.handlers.overlay_store.group_release import (
    GroupDeleter,
    release_quietly,
)
from omnimarket.protocols.protocol_bus_record_reader import ProtocolBusRecordReader

OpenBus = Callable[[], Any]


class OverlayStoreReadOnlyError(RuntimeError):
    """A host asked to write the store: the loader publishes and the projection stores."""


def reader_cursor_path(environ: Mapping[str, str], broker: str) -> Path | None:
    """The copy of the store that the readers of this host share, one per broker, beside the snapshots the host keeps; None
    on a host whose overlay home declares no snapshot root."""
    from omnimarket.nodes.node_overlay_store_read_effect.runtime_overlay_store_read import (
        host_snapshot_root,
    )

    root = host_snapshot_root(environ)
    name = hashlib.sha256(broker.encode("utf-8")).hexdigest()[:12]
    return None if root is None else root / f".readers-{name}.json"


class BusSnapshotOverlayStore:
    """Reads the snapshot topic; a host never writes the store."""

    def __init__(
        self,
        *,
        open_bus: OpenBus,
        topic: str,
        group_prefix: str,
        window_s: float,
        group_id: str | None = None,
        catch_up_budget_s: float = 0.0,
        idle_stop_s: float = 0.0,
        max_window_s: float = 0.0,
        tail_max_age_s: float = 0.0,
        group_deleter: GroupDeleter | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._open_bus = open_bus
        self._topic = topic
        self._group_prefix = group_prefix
        self._window_s = window_s
        self._group_id = group_id
        self._catch_up_budget_s = catch_up_budget_s
        self._idle_stop_s = idle_stop_s
        self._max_window_s = max(max_window_s, window_s)
        self._tail_max_age_s = tail_max_age_s
        self._group_deleter = group_deleter
        self._clock = clock
        self._tail_loaded_at: datetime | None = None
        self.delivered = 0
        self._newest: dict[str, dict[str, JsonType]] | None = None
        self.malformed = 0

    @property
    def resumes(self) -> bool:
        """True when the consumer group is stable, so no record in the window means nothing new, not nothing held."""
        return self._group_id is not None

    async def write_version(self, record: Mapping[str, JsonType]) -> bool:
        raise OverlayStoreReadOnlyError(
            f"a host writes no version of {record.get('overlay_id')}: "
            "the loader publishes and the projection stores"
        )

    async def read_current(self, overlay_id: str) -> Mapping[str, JsonType] | None:
        if self._newest is None:
            self._newest = await self._listen()
        return self._newest.get(overlay_id)

    async def refresh(self) -> None:
        """Forget what was read: the next read listens again, so a record committed since is reached."""
        self._newest = None

    async def read_through(
        self, overlay_id: str, revision: str
    ) -> Mapping[str, JsonType] | None:
        """The newest record of the overlay, listening on while it is not of ``revision`` and windows still deliver.

        Only a stable group has a position to listen on from; a fresh group replays from the earliest offset every
        window, so a second window would deliver the same prefix and nothing is asked of it."""
        record = await self.read_current(overlay_id)
        windows = 1
        spare = int(self._catch_up_budget_s // self._window_s) if self.resumes else 0
        while (
            spare > 0
            and self.delivered > 0
            and not _is_of(record, revision)
            and self._newest is not None
        ):
            spare -= 1
            windows += 1
            for held_id, more in (await self._listen()).items():
                held = self._newest.get(held_id)
                if held is None or datetime.fromisoformat(
                    str(more["loaded_at"])
                ) >= datetime.fromisoformat(str(held["loaded_at"])):
                    self._newest[held_id] = more
            record = self._newest.get(overlay_id)
        return record

    async def _listen(self) -> dict[str, dict[str, JsonType]]:
        newest: dict[str, dict[str, JsonType]] = {}
        self.delivered = 0
        self._tail_loaded_at = None
        loop = asyncio.get_running_loop()
        last_delivery = loop.time()

        async def on_message(message: Any) -> None:
            nonlocal last_delivery
            self.delivered += 1
            last_delivery = loop.time()
            try:
                record = json.loads(bytes(message.value).decode("utf-8"))
                overlay_id = str(record["overlay_id"])
                loaded_at = datetime.fromisoformat(str(record["loaded_at"]))
            except (ValueError, KeyError, TypeError, UnicodeDecodeError):
                self.malformed += 1
                return
            # A time with no offset is taken as UTC, so the tail age never subtracts a naive time from an aware one.
            tail = loaded_at if loaded_at.tzinfo else loaded_at.replace(tzinfo=UTC)
            if self._tail_loaded_at is None or tail > self._tail_loaded_at:
                self._tail_loaded_at = tail
            held = newest.get(overlay_id)
            if held is None or loaded_at >= datetime.fromisoformat(
                str(held["loaded_at"])
            ):
                newest[overlay_id] = cast("dict[str, JsonType]", record)

        async with self._open_bus() as bus:
            if self._group_id is None and (found := log_reader_of(bus)) is not None:
                return await self._read_by_position(bus, *found)
            subscribe = cast("Callable[..., Awaitable[Any]]", bus.subscribe)
            # A broker replays from the earliest retained offset; the in-memory bus takes no such policy.
            extra = (
                {"auto_offset_reset": "earliest"}
                if "auto_offset_reset" in inspect.signature(bus.subscribe).parameters
                else {}
            )
            group_id = self._group_id or f"{self._group_prefix}.{uuid.uuid4().hex}"
            stop = await subscribe(
                self._topic, on_message=on_message, group_id=group_id, **extra
            )
            try:
                await self._wait(loop, lambda: last_delivery)
            finally:
                await stop()
                # A per-call group is deleted when the read ends (OMN-21996); a stable group is the reader's own.
                if self._group_id is None:
                    await release_quietly(self._group_deleter, bus, group_id)
        return newest

    async def _read_by_position(
        self, bus: Any, reader: ProtocolBusRecordReader, broker: str
    ) -> dict[str, dict[str, JsonType]]:
        """Every overlay's newest record at the log's end, through the copy this host's readers share."""
        from omnimarket.handlers.overlay_store.store_bus_to_end import (
            BusEndOffsetOverlayStore,
        )

        with contextlib.ExitStack() as own:
            cursor = reader_cursor_path(os.environ, broker)
            if cursor is None:
                own_dir = own.enter_context(tempfile.TemporaryDirectory())
                cursor = Path(own_dir) / "cursor.json"
            log = BusEndOffsetOverlayStore(
                open_bus=lambda: contextlib.nullcontext(bus),
                reader_of=lambda _bus: reader,
                topic=self._topic,
                cursor_path=cursor,
                source=f"{broker}|{self._topic}",
                budget_s=self._max_window_s,
            )
            newest = dict(await log.read_all())
        self.delivered = log.delivered
        return newest

    async def _wait(
        self, loop: asyncio.AbstractEventLoop, last_delivery: Callable[[], float]
    ) -> None:
        """Hold the listen open: one window, or with ``idle_stop_s`` until records stop arriving (bounded by ``max_window_s``)."""
        started = loop.time()
        if self._idle_stop_s <= 0:
            await asyncio.sleep(self._window_s)
            return
        while True:
            now = loop.time()
            if now - started >= self._max_window_s:
                return
            quiet = now - last_delivery()
            if (
                quiet >= self._idle_stop_s
                and self._reached_tail()
                and (now - started >= self._window_s or self.delivered)
            ):
                return
            await asyncio.sleep(min(self._idle_stop_s / 4, 0.25))

    def _reached_tail(self) -> bool:
        """True when a quiet spell may be taken as the end of the log: no tail bound is set, or the newest record
        delivered was loaded within it. An empty topic with a bound set listens to ``max_window_s``."""
        if self._tail_max_age_s <= 0:
            return True
        if self._tail_loaded_at is None:
            return False
        age = (self._clock() - self._tail_loaded_at).total_seconds()
        return age <= self._tail_max_age_s


def _is_of(record: Mapping[str, JsonType] | None, revision: str) -> bool:
    """True when the record's source ref names ``revision``."""
    return (
        record is not None
        and str(record.get("source_ref", "")).rpartition("@")[2] == revision
    )


__all__ = [
    "BusSnapshotOverlayStore",
    "OverlayStoreReadOnlyError",
    "reader_cursor_path",
]
