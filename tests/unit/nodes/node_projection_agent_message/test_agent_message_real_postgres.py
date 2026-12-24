# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28236: real-Postgres write-path gate for the agent message projection.

Only a real Postgres evaluates the writer's own INSERT: ``ON CONFLICT DO NOTHING`` with no target against both the
primary key on partition and offset and the partial unique index on sender and message id, and ``RETURNING`` on a row
it refused. A throwaway schema carries the node's real migrations, so concurrent runs never collide. Without a
reachable database the tests skip.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from uuid import uuid4

import asyncpg
import pytest

from omnimarket.nodes.node_projection_agent_message.writer_agent_message import (
    AgentMessageRowWriter,
)
from omnimarket.projection.runner import MessageMeta
from tests.helpers.isolated_schema_sql import for_isolated_schema

TOPIC = "onex.evt.omnimarket.agent-message.v1"
MIGRATIONS = (
    Path(__file__).resolve().parents[4]
    / "src/omnimarket/nodes/node_projection_agent_message/migrations"
)


def _secret() -> str:
    return os.environ.get(
        "INTEGRATION_POSTGRES_PASSWORD", os.environ.get("POSTGRES_PASSWORD", "")
    )


async def _connect_or_skip() -> asyncpg.Connection:
    if not _secret():
        pytest.skip("no Postgres password set for the OMN-28236 write-path gate")
    try:
        return await asyncpg.connect(
            host=os.environ.get("INTEGRATION_POSTGRES_HOST", "localhost"),
            port=int(os.environ.get("INTEGRATION_POSTGRES_PORT", "5432")),
            user=os.environ.get("INTEGRATION_POSTGRES_USER", "postgres"),
            password=_secret(),
            database=os.environ.get("INTEGRATION_POSTGRES_DB", "omnibase_infra"),
        )
    except (OSError, asyncpg.PostgresError) as exc:
        pytest.skip(f"no reachable Postgres for the OMN-28236 write-path gate: {exc}")
        raise AssertionError("unreachable") from exc


class _ConnectionDb:
    """The one method the writer calls, bound to one disposable connection; it answers rows as the adapter does."""

    def __init__(self, connection: asyncpg.Connection) -> None:
        self._connection = connection

    async def execute(self, sql: str, *args: Any) -> list[Any]:
        return list(await self._connection.fetch(for_isolated_schema(sql), *args))


@asynccontextmanager
async def _migrated() -> AsyncIterator[tuple[AgentMessageRowWriter, Any]]:
    connection = await _connect_or_skip()
    schema = f"omn28236_{uuid4().hex[:12]}"
    try:
        await connection.execute(f'CREATE SCHEMA "{schema}"')
        await connection.execute(f'SET search_path TO "{schema}"')
        for name in (
            "0000_create_agent_messages.sql",
            "0002_agent_messages_one_row_per_message.sql",
        ):
            sql = for_isolated_schema((MIGRATIONS / name).read_text())
            await connection.execute(sql)
        # Both migrations can run twice on the same database.
        await connection.execute(
            for_isolated_schema(
                (MIGRATIONS / "0002_agent_messages_one_row_per_message.sql").read_text()
            )
        )
        writer = AgentMessageRowWriter()
        writer._db = _ConnectionDb(connection)  # type: ignore[assignment]
        yield writer, connection
    finally:
        await connection.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
        await connection.close()


def _wire(**over: object) -> dict[str, Any]:
    base: dict[str, Any] = {
        "from": "claude-a",
        "to": "codex-b",
        "thread": "proof-28236",
        "kind": "message",
        "text": "synthetic proof message",
        "sent_at": "2026-11-24T22:17:00+00:00",
        "platform": "claude",
        "message_id": "m-1",
    }
    base.update(over)
    return base


@pytest.mark.integration
async def test_a_resend_and_a_replay_are_one_row_and_other_messages_are_kept() -> None:
    async with _migrated() as (writer, connection):
        records: list[tuple[int, dict[str, Any]]] = [
            (0, _wire()),
            (0, _wire()),  # the same record again
            (1, _wire(sent_at="2026-11-24T22:18:00+00:00")),  # the message sent again
            (2, _wire(**{"from": "codex-b"})),
            (3, _wire(message_id="m-2")),
        ]
        no_id = _wire()
        del no_id["message_id"]
        records += [(4, no_id), (5, no_id)]
        for offset, payload in records:
            assert await writer.project_event(
                TOPIC,
                payload,
                MessageMeta(partition=0, offset=offset, fallback_id=f"r-{offset}"),
            )
        stored = await connection.fetch(
            "SELECT source_offset FROM agent_messages ORDER BY source_offset"
        )
        assert [r["source_offset"] for r in stored] == [0, 2, 3, 4, 5]
        board = await connection.fetchval("SELECT COUNT(*) FROM agent_message_board")
        assert board == 5
