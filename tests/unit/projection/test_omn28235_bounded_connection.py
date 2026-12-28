# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28235: a pooled read is never held, or waited for, without end.

The pool double keeps asyncpg's two behaviors that matter here: it holds a
fixed number of connections, and a silent connection never answers a statement
and never finishes leaving its transaction.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any, cast

import pytest

from omnimarket.handlers import projection_bounded_pool
from omnimarket.handlers.projection_bounded_pool import BoundedPool
from omnimarket.projection.models import ProjectionTableConfig
from omnimarket.projection.table_reader import (
    DEFAULT_DSN_ENV,
    TableRowSource,
)

pytestmark = pytest.mark.unit

_TOPIC = "onex.snapshot.projection.omn28235.v1"


class _Connection:
    def __init__(self) -> None:
        self.silent = False
        self.terminated = False

    @asynccontextmanager
    async def transaction(self, **_: Any) -> AsyncIterator[None]:
        try:
            yield
        finally:
            await self._answer()

    async def execute(self, *_: Any) -> None:
        await self._answer()

    async def _answer(self) -> None:
        if self.silent and not self.terminated:
            await asyncio.Event().wait()

    def terminate(self) -> None:
        self.terminated = True


class _Pool:
    def __init__(self, size: int = 4) -> None:
        self.free: asyncio.Queue[_Connection] = asyncio.Queue()
        self.opened = [_Connection() for _ in range(size)]
        for connection in self.opened:
            self.free.put_nowait(connection)

    @asynccontextmanager
    async def acquire(
        self, *, timeout: float | None = None
    ) -> AsyncIterator[_Connection]:
        connection = await asyncio.wait_for(self.free.get(), timeout)
        try:
            yield connection
        finally:
            if connection.terminated:
                connection = _Connection()
                self.opened.append(connection)
            self.free.put_nowait(connection)


def _topics() -> dict[str, ProjectionTableConfig]:
    return {
        _TOPIC: ProjectionTableConfig(
            topic=_TOPIC,
            table="consumer_flow_windows",
            schema_name="public",
            relation_schema="public",
            columns=("consumer_group",),
            order_by="consumer_group ASC",
            limit=10,
            bus_backed=True,
            key_columns=("consumer_group",),
        )
    }


def _source(pool: _Pool, monkeypatch: pytest.MonkeyPatch) -> TableRowSource:
    monkeypatch.setattr(projection_bounded_pool, "_HELD_LIMIT_SECONDS", 0.2)
    monkeypatch.setattr(projection_bounded_pool, "_ROLLBACK_LIMIT_SECONDS", 0.2)
    monkeypatch.setattr(projection_bounded_pool, "_QUEUE_LIMIT_SECONDS", 0.2)
    source = TableRowSource(environ={DEFAULT_DSN_ENV: "postgresql://unused/db"})

    async def _pool(cfg: ProjectionTableConfig) -> Any:
        return BoundedPool(cast(Any, pool))

    monkeypatch.setattr(source, "_pool", _pool)
    return source


async def test_silent_connection_is_terminated_and_the_next_check_is_ready(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pool = _Pool(size=1)
    silent = pool.opened[0]
    silent.silent = True
    source = _source(pool, monkeypatch)

    ready, body = await asyncio.wait_for(source.readiness(_topics()), timeout=5)

    assert not ready
    assert body["failures"][_TOPIC]["error"] == "projection_database_unavailable"
    assert silent.terminated
    ready, body = await asyncio.wait_for(source.readiness(_topics()), timeout=5)
    assert ready, body


async def test_exhausted_pool_refuses_by_name_instead_of_waiting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pool = _Pool(size=1)
    pool.free.get_nowait()
    source = _source(pool, monkeypatch)

    ready, body = await asyncio.wait_for(source.readiness(_topics()), timeout=5)

    assert not ready
    assert body["failures"][_TOPIC]["error"] == "projection_database_unavailable"
