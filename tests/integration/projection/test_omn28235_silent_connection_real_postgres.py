# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28235: a real asyncpg pool whose open connections go silent.

The reader reaches its database through a TCP proxy. ``silence()`` stops
forwarding on every connection that is already open, with no FIN and no RST,
while new connections work. Without a bound on a held connection the reader
never answers again: the query times out, the rollback then waits for a cancel
reply that never comes, and every pool holder stays taken.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator
from contextlib import suppress
from urllib.parse import quote_plus

import pytest

from omnimarket.handlers import projection_bounded_pool
from omnimarket.projection import table_reader
from omnimarket.projection.models import ProjectionTableConfig
from omnimarket.projection.table_reader import (
    DEFAULT_DSN_ENV,
    TableRowSource,
)
from tests.test_omn15359_ac3_replay_real_postgres import local_postgres

pytestmark = pytest.mark.integration


class _SilencingProxy:
    """Forward TCP to PostgreSQL; ``silence()`` drops the open connections' bytes."""

    def __init__(self, upstream: tuple[str, int] | str) -> None:
        self._upstream = upstream
        self._links: list[dict[str, bool]] = []
        self._writers: list[asyncio.StreamWriter] = []
        self._server: asyncio.Server | None = None
        self.port = 0

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.port = self._server.sockets[0].getsockname()[1]

    def silence(self) -> None:
        for link in self._links:
            link["silent"] = True

    async def stop(self) -> None:
        assert self._server is not None
        self._server.close()
        for writer in self._writers:
            writer.transport.abort()

    async def _handle(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        link = {"silent": False}
        self._links.append(link)
        if isinstance(self._upstream, str):
            up_reader, up_writer = await asyncio.open_unix_connection(self._upstream)
        else:
            up_reader, up_writer = await asyncio.open_connection(*self._upstream)
        self._writers += [writer, up_writer]

        async def pump(
            source: asyncio.StreamReader, sink: asyncio.StreamWriter
        ) -> None:
            with suppress(OSError):
                while data := await source.read(65536):
                    if not link["silent"]:
                        sink.write(data)
                        await sink.drain()
            if not link["silent"]:
                sink.close()

        await asyncio.gather(pump(reader, up_writer), pump(up_reader, writer))


@pytest.fixture
async def proxied(
    request: pytest.FixtureRequest,
) -> AsyncIterator[tuple[_SilencingProxy, str]]:
    """CI's INTEGRATION_POSTGRES_* database when set, else a disposable local one."""
    password = os.environ.get("INTEGRATION_POSTGRES_PASSWORD")
    if password:
        upstream: tuple[str, int] | str = (
            os.environ.get("INTEGRATION_POSTGRES_HOST", "localhost"),
            int(os.environ.get("INTEGRATION_POSTGRES_PORT", "5432")),
        )
        database = os.environ.get("INTEGRATION_POSTGRES_DB", "omnibase_infra")
        user = os.environ.get("INTEGRATION_POSTGRES_USER", "postgres")
        login = f"{quote_plus(user)}:{quote_plus(password)}"
    else:
        pg = request.getfixturevalue(local_postgres.__name__)[0]
        upstream = f"{pg.host}/.s.PGSQL.5432"
        database, login = pg.database, "postgres"
    proxy = _SilencingProxy(upstream)
    await proxy.start()
    try:
        yield proxy, f"postgresql://{login}@127.0.0.1:{proxy.port}/{database}"
    finally:
        await proxy.stop()


def _topics(count: int) -> dict[str, ProjectionTableConfig]:
    """More served exposures than the pool holds connections."""
    topics = {}
    for index in range(count):
        topic = f"onex.snapshot.projection.omn28235.t{index}.v1"
        topics[topic] = ProjectionTableConfig(
            topic=topic,
            table="pg_class",
            schema_name="public",
            relation_schema="pg_catalog",
            columns=("relname",),
            order_by="relname ASC",
            limit=10,
            bus_backed=True,
            key_columns=("relname",),
        )
    return topics


async def test_silent_connection_is_dropped_and_readiness_answers_again(
    proxied: tuple[_SilencingProxy, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    proxy, dsn = proxied
    monkeypatch.setattr(table_reader, "_COMMAND_TIMEOUT_SECONDS", 0.5)
    monkeypatch.setattr(projection_bounded_pool, "_HELD_LIMIT_SECONDS", 1.0)
    source = TableRowSource(environ={DEFAULT_DSN_ENV: dsn})
    topics = _topics(12)
    try:
        ready, _ = await source.readiness(topics)
        assert ready

        proxy.silence()
        ready, body = await asyncio.wait_for(source.readiness(topics), timeout=10)
        assert not ready, body

        ready, body = await asyncio.wait_for(source.readiness(topics), timeout=10)
        assert ready, body
    finally:
        with suppress(TimeoutError):
            await asyncio.wait_for(source.close(), timeout=2)
