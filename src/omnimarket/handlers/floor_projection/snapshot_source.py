# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Where the reader gets the publications on a snapshot topic: held in memory by default, the broker as the real backend."""

from __future__ import annotations

import asyncio
import inspect
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Any, Protocol, cast

from omnimarket.handlers.overlay_store.group_release import (
    GroupDeleter,
    release_quietly,
)
from omnimarket.models.model_bus_record import ModelBusRecord

OpenBus = Callable[[], Any]


class ProtocolSnapshotSource(Protocol):
    """Every publication a topic holds within one read, oldest first. A broker that cannot be reached raises."""

    async def publications(self, topic: str) -> Sequence[bytes]: ...


class InMemorySnapshotSource:
    """The default: the publications a test or a drill holds, by topic."""

    def __init__(self, held: Mapping[str, Sequence[bytes]] | None = None) -> None:
        self._held = {topic: list(values) for topic, values in (held or {}).items()}

    async def publications(self, topic: str) -> Sequence[bytes]:
        return tuple(self._held.get(topic, ()))


class ProtocolTopicEndReader(Protocol):
    """Every record a topic holds, up to the end it had when the read began; a null value arrives as empty bytes."""

    async def read_to_end(self, topic: str) -> Sequence[ModelBusRecord]: ...


class BusPositionSnapshotSource:
    """What a compacted topic holds now, read by position: no consumer group, and a tombstone deletes its key (OMN-19998).

    A subscription cannot carry a null value: the bus client treats a tombstone as a record it could not read, and
    without a dead-letter right holds its position there for good.
    """

    def __init__(
        self,
        *,
        open_bus: OpenBus,
        reader_of: Callable[[Any], ProtocolTopicEndReader],
        timeout_s: float,
    ) -> None:
        self._open_bus = open_bus
        self._reader_of = reader_of
        self._timeout_s = timeout_s

    async def publications(self, topic: str) -> Sequence[bytes]:
        async with self._open_bus() as bus:
            records = await asyncio.wait_for(
                self._reader_of(bus).read_to_end(topic), self._timeout_s
            )
        held: dict[tuple[int, bytes | int], bytes] = {}
        for record in records:
            at = (
                record.partition,
                record.offset if record.key is None else record.key,
            )
            # A key written again moves behind what came between: the fold gives a tie to the later arrival.
            held.pop(at, None)
            if record.value:
                held[at] = record.value
        return tuple(held.values())


class BusSnapshotSource:
    """Listens on a topic for one window from the earliest retained offset, under a fresh consumer group that the read deletes when it ends (OMN-21996)."""

    def __init__(
        self,
        *,
        open_bus: OpenBus,
        group_prefix: str,
        window_s: float,
        group_deleter: GroupDeleter | None = None,
    ) -> None:
        self._open_bus = open_bus
        self._group_prefix = group_prefix
        self._window_s = window_s
        self._group_deleter = group_deleter

    async def publications(self, topic: str) -> Sequence[bytes]:
        received: list[bytes] = []

        async def on_message(message: Any) -> None:
            received.append(bytes(message.value))

        async with self._open_bus() as bus:
            subscribe = cast("Callable[..., Awaitable[Any]]", bus.subscribe)
            # A broker replays from the earliest retained offset; the in-memory bus takes no such policy.
            extra = (
                {"auto_offset_reset": "earliest"}
                if "auto_offset_reset" in inspect.signature(bus.subscribe).parameters
                else {}
            )
            group_id = f"{self._group_prefix}.{uuid.uuid4().hex}"
            stop = await subscribe(
                topic, on_message=on_message, group_id=group_id, **extra
            )
            try:
                await asyncio.sleep(self._window_s)
            finally:
                await stop()
                # The per-call group is deleted when the read ends (OMN-21996).
                await release_quietly(self._group_deleter, bus, group_id)
        return tuple(received)
