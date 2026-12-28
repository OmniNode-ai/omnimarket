# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The projection reader's connection pool and its time bounds (OMN-28235)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from importlib.resources import files
from typing import Any, Protocol

import yaml

_BOUNDS = yaml.safe_load(
    (files("omnimarket.handlers") / "contract.yaml").read_text(encoding="utf-8")
)["projection_connection_pool"]

POOL_MAX_SIZE: int = _BOUNDS["pool_max_size"]
#: The longest one read holds a pooled connection, above the command timeout so
#: a statement that times out and is cancelled normally ends on its own
#: (OMN-28235).
_HELD_LIMIT_SECONDS: float = _BOUNDS["held_limit_seconds"]
#: How long past that the rollback of a read ended at its bound may take.
_ROLLBACK_LIMIT_SECONDS: float = _BOUNDS["rollback_limit_seconds"]
#: The longest a read waits for a free pooled connection (OMN-28235).
_QUEUE_LIMIT_SECONDS: float = _BOUNDS["queue_limit_seconds"]


class ProtocolConnectionPool(Protocol):
    """What the bound needs of a pool; the database client stays with the reader."""

    def acquire(
        self, *, timeout: float | None = None
    ) -> AbstractAsyncContextManager[Any]: ...

    async def close(self) -> None: ...


class BoundedPool:
    """A pool no read waits on, or holds a connection of, without end (OMN-28235).

    A connection whose peer stops answering, with no close reaching this
    process, never finishes: the statement times out, and the rollback then
    waits for a cancel reply that never comes. asyncpg puts no bound on that
    wait, so each such read kept its pool holder, and once all were kept every
    later read, readiness included, waited until the process was replaced. A
    read past its bound, or timed out, drops its connection, so the holder
    opens a new one.
    """

    def __init__(self, pool: ProtocolConnectionPool) -> None:
        self._pool = pool

    @asynccontextmanager
    async def acquire(self) -> AsyncIterator[Any]:
        # The timeout bounds the wait here and the reset at release.
        async with self._pool.acquire(timeout=_QUEUE_LIMIT_SECONDS) as connection:
            try:
                # The inner bound ends the statement. The outer one ends the
                # rollback that follows, which on a silent peer never returns.
                async with (
                    asyncio.timeout(_HELD_LIMIT_SECONDS + _ROLLBACK_LIMIT_SECONDS),
                    asyncio.timeout(_HELD_LIMIT_SECONDS),
                ):
                    yield connection
            except (TimeoutError, asyncio.CancelledError):
                connection.terminate()
                raise

    async def close(self) -> None:
        await self._pool.close()
