# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The bus record reader over the in-memory event bus: positions are offsets into the bus's own event history."""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Protocol

from omnibase_core.models.event_bus.model_event_headers import ModelEventHeaders

from omnimarket.models.model_bus_record import ModelBusPosition, ModelBusRecord

_POLL_INTERVAL_S = 0.01
_WHOLE_HISTORY = 2**31


class ProtocolHeldEvent(Protocol):
    """The fields of an in-memory event message the reader uses."""

    @property
    def topic(self) -> str: ...

    @property
    def key(self) -> bytes | None: ...

    @property
    def value(self) -> bytes: ...

    @property
    def headers(self) -> ModelEventHeaders: ...

    @property
    def offset(self) -> str | None: ...

    @property
    def partition(self) -> int | None: ...


class ProtocolEventHistory(Protocol):
    """The history read of the in-memory event bus."""

    async def get_event_history(
        self, limit: int = ..., topic: str | None = ...
    ) -> list[ProtocolHeldEvent]: ...


def _wire_headers(headers: ModelEventHeaders) -> tuple[tuple[str, bytes], ...]:
    """The set header fields as text, the way the Kafka bus writes them."""
    fields = headers.model_dump(mode="json", exclude_none=True)
    return tuple(
        (
            name,
            str(getattr(headers, name) if isinstance(value, dict) else value).encode(),
        )
        for name, value in fields.items()
    )


def _record(held: ProtocolHeldEvent) -> ModelBusRecord:
    return ModelBusRecord(
        topic=held.topic,
        partition=held.partition or 0,
        offset=int(held.offset or 0),
        key=held.key,
        value=held.value,
        headers=_wire_headers(held.headers),
    )


class _InmemoryReadSession:
    def __init__(
        self,
        bus: ProtocolEventHistory,
        topics: tuple[str, ...],
        positions: tuple[ModelBusPosition, ...],
        since: datetime | None = None,
    ) -> None:
        self._bus = bus
        self._topics = topics
        self._since = since
        self._next = {(p.topic, p.partition): p.offset for p in positions}

    async def _held(self, max_records: int) -> tuple[ModelBusRecord, ...]:
        found: list[ModelBusRecord] = []
        for topic in self._topics:
            for held in await self._bus.get_event_history(_WHOLE_HISTORY, topic):
                if self._since is not None and held.headers.timestamp < self._since:
                    continue
                record = _record(held)
                if record.offset >= self._next.get((topic, record.partition), 0):
                    found.append(record)
        taken = tuple(found[:max_records])
        for record in taken:
            self._next[(record.topic, record.partition)] = record.offset + 1
        return taken

    async def poll(
        self, *, max_records: int, wait_s: float
    ) -> tuple[ModelBusRecord, ...]:
        deadline = time.monotonic() + wait_s
        while True:
            records = await self._held(max_records)
            remaining = deadline - time.monotonic()
            if records or remaining <= 0:
                return records
            await asyncio.sleep(min(_POLL_INTERVAL_S, remaining))


class InmemoryBusRecordReader:
    """Reads the in-memory bus; what it can return is what that bus's bounded history still holds."""

    def __init__(self, bus: ProtocolEventHistory) -> None:
        self._bus = bus

    @asynccontextmanager
    async def open(
        self, topics: tuple[str, ...], positions: tuple[ModelBusPosition, ...]
    ) -> AsyncIterator[_InmemoryReadSession]:
        yield _InmemoryReadSession(self._bus, topics, positions)

    @asynccontextmanager
    async def open_since(
        self, topics: tuple[str, ...], since: datetime
    ) -> AsyncIterator[_InmemoryReadSession]:
        yield _InmemoryReadSession(self._bus, topics, (), since)

    async def read_since(
        self, topic: str, since: datetime
    ) -> tuple[ModelBusRecord, ...]:
        return tuple(
            _record(held)
            for held in await self._bus.get_event_history(_WHOLE_HISTORY, topic)
            if held.headers.timestamp >= since
        )


__all__ = ["InmemoryBusRecordReader", "ProtocolEventHistory", "ProtocolHeldEvent"]
