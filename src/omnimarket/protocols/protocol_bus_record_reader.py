# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The seam through which a node reads the runtime's event bus from a position it holds itself.

A subscription hands each record out once, to a consumer group whose progress the broker keeps. A reader that must give
the same records for the same position again, such as an HTTPS pull whose client holds the cursor, needs the other form:
no group, no commit, and the caller names where to start. The container supplies the implementation over its own bus.
"""

from __future__ import annotations

from contextlib import AbstractAsyncContextManager
from datetime import datetime
from typing import Protocol, runtime_checkable

from omnimarket.models.model_bus_record import ModelBusPosition, ModelBusRecord


class BusReadUnavailableError(RuntimeError):
    """The bus could not be read, so nothing is known about what it holds; never the same as an empty read."""


@runtime_checkable
class ProtocolBusReadSession(Protocol):
    """One open read; each poll continues after the records the last one returned."""

    async def poll(
        self, *, max_records: int, wait_s: float
    ) -> tuple[ModelBusRecord, ...]:
        """The next records, in offset order within a partition; waits up to ``wait_s`` only when none is held."""
        ...


@runtime_checkable
class ProtocolBusRecordReader(Protocol):
    """Reads topics of the runtime's event bus from given positions; joins no group and commits nothing."""

    def open(
        self, topics: tuple[str, ...], positions: tuple[ModelBusPosition, ...]
    ) -> AbstractAsyncContextManager[ProtocolBusReadSession]:
        """Open a read of ``topics``.

        A partition with no position, or with one the bus no longer holds, starts at its oldest retained record. A
        topic the bus does not hold has no records.
        """
        ...

    def open_since(
        self, topics: tuple[str, ...], since: datetime
    ) -> AbstractAsyncContextManager[ProtocolBusReadSession]:
        """Open a read of ``topics`` whose first record of each partition is the first one from ``since`` on."""
        ...

    async def read_since(
        self, topic: str, since: datetime
    ) -> tuple[ModelBusRecord, ...]:
        """Every record of ``topic`` from ``since`` to the end as it stood when the read began."""
        ...


__all__ = [
    "BusReadUnavailableError",
    "ProtocolBusReadSession",
    "ProtocolBusRecordReader",
]
