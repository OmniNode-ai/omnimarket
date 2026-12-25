# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Tool identity survives the runtime writer and the install-alert reader."""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from omnimarket.models.hook_install_emission import (
    ModelHookInstallDeclared,
    ModelHookInstallEmissionRequest,
    ModelHookInstallRequiredKind,
)
from omnimarket.models.hook_install_emission.model_hook_install_emission import (
    Actor,
    Tool,
)
from omnimarket.nodes.node_hook_install_emission_compute.handlers import (
    HandlerHookInstallEmission,
)
from omnimarket.nodes.node_hook_install_silence_alert_effect.handlers import (
    postgres_events_reader as reader_module,
)
from omnimarket.nodes.node_projection_claude_hook_events.handlers import (
    handler_claude_hook_events_writer as writer_module,
)

NOW = datetime(2026, 11, 25, 12, tzinfo=UTC)
TOOLS: tuple[Tool, ...] = ("claude", "codex")
FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "claude_hook_capture"


class _ProjectionDatabase:
    """Execute the writer's INSERT in SQLite, adapting only PostgreSQL syntax.

    This exercises the real conflict expression rather than implementing its
    intended result in a fake. PostgreSQL migration proof remains separate.
    """

    def __init__(self) -> None:
        self.connection = sqlite3.connect(":memory:", check_same_thread=False)
        self.connection.row_factory = sqlite3.Row
        match = re.search(
            r"AS existing\s*\((.*?)\)\s*VALUES",
            writer_module._INSERT_EVENT,
            re.DOTALL,
        )
        assert match is not None
        columns = [column.strip() for column in match[1].split(",")]
        declarations = [
            f"{column} TEXT" + (" PRIMARY KEY" if column == "event_id" else "")
            for column in columns
        ]
        declarations.append("projection_cursor INTEGER DEFAULT 1")
        self.connection.execute(
            "CREATE TABLE claude_hook_events (" + ", ".join(declarations) + ")"
        )

    async def connect(self) -> None:
        pass

    async def close(self) -> None:
        pass

    async def execute(self, query: str, *params: Any) -> list[dict[str, Any]]:
        if query == writer_module._INSERT_EVENTS_BATCH:
            return self._insert_batch(query, params[0])
        if query != writer_module._INSERT_EVENT:
            return []
        sql = query.replace("omninode_internal.", "")
        sql = sql.replace("::jsonb", "").replace("NOW()", "CURRENT_TIMESTAMP")
        sql = sql.replace("(xmax = 0)", "1")
        sql = re.sub(r"\$\d+", "?", sql)
        bound = tuple(
            json.dumps(value)
            if isinstance(value, list)
            else str(value)
            if value is not None
            else None
            for value in params
        )
        return [dict(row) for row in self.connection.execute(sql, bound)]

    def _insert_batch(self, query: str, document: str) -> list[dict[str, Any]]:
        """Run the batch statement's own conflict clause once per document row."""
        tail = query[query.index("ON CONFLICT") :]
        tail = tail.replace("(xmax = 0)", "1")
        columns = writer_module._EVENT_COLUMNS
        sql = (
            "INSERT INTO claude_hook_events AS existing ("
            + ", ".join(columns)
            + ", ingested_at) VALUES ("
            + ", ".join("?" for _ in columns)
            + ", CURRENT_TIMESTAMP) "
            + tail
        )
        returned: list[dict[str, Any]] = []
        for row in json.loads(document):
            bound = tuple(
                json.dumps(row[name])
                if isinstance(row[name], list | dict)
                else str(row[name])
                if row[name] is not None
                else None
                for name in columns
            )
            returned.extend(
                dict(found) for found in self.connection.execute(sql, bound)
            )
        return returned


class _Cursor:
    def __init__(self, database: _ProjectionDatabase) -> None:
        self._cursor = database.connection.cursor()

    def __enter__(self) -> _Cursor:
        return self

    def __exit__(self, *exc: object) -> None:
        self._cursor.close()

    def execute(self, query: str, params: tuple[datetime]) -> None:
        sql = query.replace("omninode_internal.", "").replace("%s", "?")
        sql = sql.replace("payload->>'actor'", "json_extract(payload, '$.actor')")
        self._cursor.execute(sql, (str(params[0]),))

    def fetchall(self) -> list[tuple[Any, ...]]:
        return [tuple(row) for row in self._cursor.fetchall()]


class _ReadConnection:
    closed = 0

    def __init__(self, database: _ProjectionDatabase) -> None:
        self._database = database

    def cursor(self) -> _Cursor:
        return _Cursor(self._database)

    def close(self) -> None:
        self.closed = 1


def _wire(actor: Actor, sequence: int | None = None) -> dict[str, Any]:
    event: dict[str, Any] = json.loads(
        (FIXTURES / "events" / "SessionStart.json").read_text()
    )
    event.update(
        actor=actor,
        host="host-a",
        event_id=str(uuid4()),
        emitted_at=(NOW - timedelta(minutes=80)).isoformat(),
    )
    if sequence is not None:
        event.update(stream="lineage", producer_seq=sequence)
    return event


@pytest.fixture
def projection() -> Any:
    database = _ProjectionDatabase()
    writer: Any = writer_module.ClaudeHookEventsProjectionWriter()
    writer._db = database
    reader = reader_module.PostgresHookInstallEventsReader(dsn="postgresql://test")
    reader._conn = _ReadConnection(database)
    try:
        yield database, writer, reader
    finally:
        writer.close_pool()
        database.connection.close()


@pytest.mark.parametrize("actor", ["claude", "codex"])
def test_wire_actor_survives_runtime_writer_and_reader(
    projection: Any, actor: Actor
) -> None:
    _, writer, reader = projection
    assert writer.handle(_wire(actor))["event_inserted"] is True
    (event,) = reader.read(NOW - timedelta(hours=4))
    assert (event.host, event.actor) == ("host-a", actor)


@pytest.mark.parametrize("codex_emits", [False, True])
def test_projected_claude_cannot_hide_a_silent_codex(
    projection: Any, codex_emits: bool
) -> None:
    _, writer, reader = projection
    writer.handle(_wire("claude"))
    if codex_emits:
        writer.handle(_wire("codex"))
    result = HandlerHookInstallEmission().handle(
        ModelHookInstallEmissionRequest(
            installs=tuple(
                ModelHookInstallDeclared(
                    host="host-a",
                    tool=tool,
                    last_session_at=NOW - timedelta(minutes=90),
                )
                for tool in TOOLS
            ),
            required_kinds=(
                ModelHookInstallRequiredKind(
                    kind="session_start", hook_event_names=("SessionStart",)
                ),
            ),
            events=tuple(reader.read(NOW - timedelta(hours=4))),
            since=NOW - timedelta(hours=4),
            read_at=NOW,
        )
    )
    assert [(alert.host, alert.tool) for alert in result.alerts] == (
        [] if codex_emits else [("host-a", "codex")]
    )


def test_legacy_actor_is_unknown_until_replay_and_sequence_is_preserved(
    projection: Any,
) -> None:
    database, writer, reader = projection
    event = _wire("codex", sequence=69)
    writer.handle(event)
    database.connection.execute("UPDATE claude_hook_events SET actor = NULL")
    with pytest.raises(RuntimeError, match="carry no actor"):
        reader.read(NOW - timedelta(hours=4))
    event.pop("producer_seq")
    event.pop("stream")
    writer.handle(event)
    row = database.connection.execute(
        "SELECT actor, producer_seq FROM claude_hook_events"
    ).fetchone()
    assert tuple(row) == ("codex", "69")


def test_sequence_repair_preserves_an_existing_actor(projection: Any) -> None:
    database, writer, _ = projection
    event = _wire("claude")
    writer.handle(event)
    event.update(actor="codex", stream="lineage", producer_seq=69)
    writer.handle(event)
    row = database.connection.execute(
        "SELECT actor, producer_seq FROM claude_hook_events"
    ).fetchone()
    assert tuple(row) == ("claude", "69")


def test_known_bad_payload_actor_read_is_refused(
    projection: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, writer, reader = projection
    writer.handle(_wire("codex"))
    monkeypatch.setattr(
        reader_module,
        "_QUERY",
        reader_module._QUERY.replace(
            "SELECT host, actor,", "SELECT host, payload->>'actor',"
        ),
    )
    with pytest.raises(RuntimeError, match="carry no actor"):
        reader.read(NOW - timedelta(hours=4))
