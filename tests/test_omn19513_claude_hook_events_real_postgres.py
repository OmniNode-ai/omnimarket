# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-19513: the claude-hook-events writer's SQL, proven against real Postgres.

Why this is not redundant with the in-memory scenario tests: those answer the
writer's statements with a Python stand-in, so the SQL itself is never run
there. Four properties of this projection live ONLY in SQL:

* the span merge (``LEAST``/``GREATEST``, a known parent replacing ``unknown``
  and never the reverse) is an ``ON CONFLICT DO UPDATE`` clause;
* ``tool_call_count`` is a recount subquery, which is what makes a replay
  converge rather than double-count;
* the event insert's replay guard is ``ON CONFLICT (event_id) DO NOTHING``;
* the bound types -- UUID, TIMESTAMPTZ, JSONB, TEXT[] -- are only enforced by a
  real driver over the extended query protocol.

The harness mirrors ``test_omn18768_runner_fleet_real_postgres_write_path.py``:
it SKIPS without a reachable database and applies the node's real migration to
a disposable schema, retargeting ``omninode_internal`` in the DDL and in the
writer's own statements.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus
from uuid import uuid4

import asyncpg
import pytest

from omnimarket.nodes.node_projection_claude_hook_events.handlers.handler_claude_hook_events_writer import (
    ClaudeHookEventsProjectionWriter,
)
from omnimarket.nodes.node_projection_claude_hook_events.handlers.handler_projection_claude_hook_events import (
    SOURCE_TOPIC,
)
from omnimarket.nodes.node_projection_claude_hook_events.models import (
    ModelClaudeHookEventWire,
)

_NODE_DIR = (
    Path(__file__).resolve().parents[1]
    / "src"
    / "omnimarket"
    / "nodes"
    / "node_projection_claude_hook_events"
)
_MIGRATIONS = (
    _NODE_DIR / "migrations" / "0000_create_claude_hook_events.sql",
    _NODE_DIR / "migrations" / "0003_add_span_model_and_description.sql",
    _NODE_DIR / "migrations" / "0005_add_goal_id.sql",
    _NODE_DIR / "migrations" / "0006_add_lane_model_host_exit_code.sql",
    _NODE_DIR / "migrations" / "0007_add_guard_refusal_and_token_usage.sql",
    _NODE_DIR / "migrations" / "0008_add_producer_sequence.sql",
    _NODE_DIR / "migrations" / "0009_add_actor.sql",
)
_FIXTURES = Path(__file__).resolve().parent / "fixtures" / "claude_hook_capture"
_SCHEMA = "omn19513_claude_hook_events_write_path_test"
_SCENARIOS = ("subagent_tree", "workflow_agent", "orphan_agent")


async def _connect_or_skip() -> asyncpg.Connection:
    password = os.environ.get(
        "INTEGRATION_POSTGRES_PASSWORD", os.environ.get("POSTGRES_PASSWORD", "")
    )
    if not password:
        pytest.skip(
            "INTEGRATION_POSTGRES_PASSWORD not set -- skipping claude-hook-events "
            "write-path DB proof"
        )
    host = os.environ.get("INTEGRATION_POSTGRES_HOST", "localhost")
    port = int(os.environ.get("INTEGRATION_POSTGRES_PORT", "5432"))
    user = os.environ.get("INTEGRATION_POSTGRES_USER", "postgres")
    db = os.environ.get("INTEGRATION_POSTGRES_DB", "omnibase_infra")
    dsn = f"postgresql://{quote_plus(user)}:{quote_plus(password)}@{host}:{port}/{db}"
    try:
        return await asyncpg.connect(dsn)
    except (OSError, asyncpg.PostgresError) as exc:  # pragma: no cover - infra
        pytest.skip(f"no reachable Postgres for claude-hook-events proof: {exc}")


def _scoped(statement: str) -> str:
    return statement.replace("omninode_internal.", f"{_SCHEMA}.").replace(
        "'omninode_internal'", f"'{_SCHEMA}'"
    )


class _ScopedConnectionAdapter:
    """The writer's adapter seam over one real connection, retargeted."""

    def __init__(self, conn: asyncpg.Connection) -> None:
        self._conn = conn

    async def connect(self) -> None:
        return None

    async def close(self) -> None:
        return None

    async def execute(self, query: str, *params: Any) -> list[dict[str, Any]]:
        rows = await self._conn.fetch(_scoped(query), *params)
        return [dict(row) for row in rows]


def _jsonl(path: Path) -> list[dict[str, Any]]:
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


async def _setup(conn: asyncpg.Connection) -> None:
    await conn.execute(f"DROP SCHEMA IF EXISTS {_SCHEMA} CASCADE")
    await conn.execute(f"CREATE SCHEMA {_SCHEMA}")
    for migration in _MIGRATIONS:
        await conn.execute(_scoped(migration.read_text(encoding="utf-8")))


def _scoped_writer(conn: asyncpg.Connection) -> ClaudeHookEventsProjectionWriter:
    """The real writer, its adapter seam retargeted at the scoped schema."""
    writer = ClaudeHookEventsProjectionWriter()
    writer._db = _ScopedConnectionAdapter(conn)  # type: ignore[assignment]
    return writer


async def _project_all(writer: ClaudeHookEventsProjectionWriter) -> None:
    for name in _SCENARIOS:
        for event in _jsonl(_FIXTURES / "scenarios" / f"{name}.events.jsonl"):
            await writer._project(writer.db, SOURCE_TOPIC, event)


def _iso(value: Any) -> Any:
    return None if value is None else value.isoformat().replace("+00:00", "Z")


async def _event_rows(conn: asyncpg.Connection) -> dict[str, dict[str, Any]]:
    rows = await conn.fetch(f"SELECT * FROM {_SCHEMA}.claude_hook_events")
    out: dict[str, dict[str, Any]] = {}
    for row in rows:
        record = dict(row)
        record.pop("ingested_at")
        record.pop("projection_cursor")
        producer_seq = record.pop("producer_seq")
        assert producer_seq is None
        row_actor = record.pop("actor")
        assert row_actor == "claude"
        # OMN-20031: no scenario event binds a goal, so both columns are NULL.
        goal_id = record.pop("goal_id")
        parent_goal_id = record.pop("parent_goal_id")
        assert goal_id is None
        assert parent_goal_id is None
        # OMN-17427: the scenario events carry no lane stamp, host or exit
        # code. A SubagentStart may carry a sidecar model, which is promoted.
        for column in ("lane", "host", "exit_code", "model"):
            record.pop(column)
        # OMN-18946: no scenario event is a refusal or a usage event.
        for column in (
            "guard",
            "refusal_reason",
            "input_tokens",
            "output_tokens",
            "cache_creation_input_tokens",
            "cache_read_input_tokens",
            "assistant_message_count",
        ):
            value = record.pop(column)
            assert value is None, column
        record["event_id"] = str(record["event_id"])
        record["correlation_id"] = str(record["correlation_id"])
        record["causation_id"] = (
            None if record["causation_id"] is None else str(record["causation_id"])
        )
        record["emitted_at"] = _iso(record["emitted_at"])
        record["payload"] = json.loads(record["payload"])
        record["content_ref_ids"] = list(record["content_ref_ids"])
        out[record["event_id"]] = record
    return out


async def _span_rows(conn: asyncpg.Connection) -> dict[tuple[str, str], dict[str, Any]]:
    rows = await conn.fetch(f"SELECT * FROM {_SCHEMA}.claude_agent_spans")
    out: dict[tuple[str, str], dict[str, Any]] = {}
    for row in rows:
        record = dict(row)
        for column in ("first_seen_at", "updated_at", "projection_cursor"):
            record.pop(column)
        record["started_at"] = _iso(record["started_at"])
        record["stopped_at"] = _iso(record["stopped_at"])
        out[(record["session_id"], record["agent_id"])] = record
    return out


def _expected() -> tuple[
    dict[str, dict[str, Any]], dict[tuple[str, str], dict[str, Any]]
]:
    events = {}
    for row in _jsonl(_FIXTURES / "expected_projection" / "claude_hook_events.jsonl"):
        row.pop("ingested_at")
        events[row["event_id"]] = row
    spans = {
        (row["session_id"], row["agent_id"]): row
        for row in _jsonl(
            _FIXTURES / "expected_projection" / "claude_agent_spans.jsonl"
        )
    }
    return events, spans


@pytest.mark.integration
async def test_scenarios_read_back_from_real_postgres() -> None:
    conn = await _connect_or_skip()
    try:
        await _setup(conn)
        writer = _scoped_writer(conn)

        await _project_all(writer)
        expected_events, expected_spans = _expected()
        assert await _event_rows(conn) == expected_events
        assert await _span_rows(conn) == expected_spans

        # A full replay converges: no new event rows, no double-counted calls.
        await _project_all(writer)
        assert await _event_rows(conn) == expected_events
        assert await _span_rows(conn) == expected_spans

        # Keep tool identity in the stored row, independently of metadata payload.
        for actor in ("claude", "codex"):
            event = json.loads((_FIXTURES / "events" / "SessionStart.json").read_text())
            event.update(actor=actor, host="host-a", event_id=str(uuid4()))
            await writer._project(writer.db, SOURCE_TOPIC, event)
            stored = await conn.fetchrow(
                f"SELECT actor, payload FROM {_SCHEMA}.claude_hook_events "
                "WHERE event_id = $1::uuid",
                event["event_id"],
            )
            assert stored["actor"] == actor
            assert "actor" not in json.loads(stored["payload"])

        # The original wire event repairs a legacy NULL, preserving sequence.
        await conn.execute(
            f"UPDATE {_SCHEMA}.claude_hook_events SET actor = NULL, producer_seq = 69 "
            "WHERE event_id = $1::uuid",
            event["event_id"],
        )
        await writer._project(writer.db, SOURCE_TOPIC, event)
        stored = await conn.fetchrow(
            f"SELECT actor, producer_seq FROM {_SCHEMA}.claude_hook_events "
            "WHERE event_id = $1::uuid",
            event["event_id"],
        )
        assert (stored["actor"], stored["producer_seq"]) == ("codex", 69)

        actor_migration = _NODE_DIR / "migrations" / "0009_add_actor.sql"
        for _ in range(2):
            await conn.execute(_scoped(actor_migration.read_text()))
        with pytest.raises(asyncpg.CheckViolationError):
            await conn.execute(
                f"UPDATE {_SCHEMA}.claude_hook_events SET actor = 'other-tool' "
                "WHERE event_id = $1::uuid",
                event["event_id"],
            )
    finally:
        await conn.execute(f"DROP SCHEMA IF EXISTS {_SCHEMA} CASCADE")
        await conn.close()


async def _project_in_batches(
    writer: ClaudeHookEventsProjectionWriter, events: list[dict[str, Any]], size: int
) -> list[dict[str, Any]]:
    outcomes: list[dict[str, Any]] = []
    for start in range(0, len(events), size):
        items = [
            (SOURCE_TOPIC, ModelClaudeHookEventWire.model_validate(event))
            for event in events[start : start + size]
        ]
        outcomes.extend(await writer._project_batch(writer.db, items))
    return outcomes


@pytest.mark.integration
@pytest.mark.parametrize("size", [1, 3, 1000])
@pytest.mark.parametrize("reverse", [False, True])
async def test_batches_read_back_the_rows_the_contract_expects(
    size: int, reverse: bool
) -> None:
    """OMN-19513: any batch size, either order, lands the contract's rows."""
    conn = await _connect_or_skip()
    try:
        await _setup(conn)
        writer = _scoped_writer(conn)
        events = [
            event
            for name in _SCENARIOS
            for event in _jsonl(_FIXTURES / "scenarios" / f"{name}.events.jsonl")
        ]
        if reverse:
            events.reverse()

        first = await _project_in_batches(writer, events, size)
        expected_events, expected_spans = _expected()
        assert await _event_rows(conn) == expected_events
        assert await _span_rows(conn) == expected_spans
        assert all(o["rows_upserted"] >= 1 for o in first)

        # A replay converges, and a replayed event with nothing to add says so.
        again = await _project_in_batches(writer, events, size)
        assert await _event_rows(conn) == expected_events
        assert await _span_rows(conn) == expected_spans
        assert all(o["event_inserted"] is False for o in again)
        for outcome in again:
            if outcome["rows_upserted"] == 0:
                assert outcome["projection_noop_reason"] == "skipped"
    finally:
        await conn.execute(f"DROP SCHEMA IF EXISTS {_SCHEMA} CASCADE")
        await conn.close()


@pytest.mark.integration
async def test_an_event_twice_in_one_batch_is_written_once() -> None:
    conn = await _connect_or_skip()
    try:
        await _setup(conn)
        writer = _scoped_writer(conn)
        event = _jsonl(_FIXTURES / "scenarios" / "subagent_tree.events.jsonl")[0]
        outcomes = await _project_in_batches(writer, [event, event], 2)
        assert [o["event_inserted"] for o in outcomes] == [True, False]
        count = await conn.fetchval(
            f"SELECT count(*) FROM {_SCHEMA}.claude_hook_events"
        )
        assert count == 1
    finally:
        await conn.execute(f"DROP SCHEMA IF EXISTS {_SCHEMA} CASCADE")
        await conn.close()


@pytest.mark.integration
async def test_the_subagent_flag_constraint_is_enforced_by_the_table() -> None:
    """The CHECK is the table's own guard, beneath the wire model's."""
    conn = await _connect_or_skip()
    try:
        await _setup(conn)
        with pytest.raises(asyncpg.CheckViolationError):
            await conn.execute(
                f"INSERT INTO {_SCHEMA}.claude_hook_events (event_id, session_id, "
                "agent_id, is_subagent, hook_event_name, correlation_id, "
                "emitted_at, source_topic) VALUES (gen_random_uuid(), 's', NULL, "
                "true, 'Stop', gen_random_uuid(), NOW(), 't')"
            )
    finally:
        await conn.execute(f"DROP SCHEMA IF EXISTS {_SCHEMA} CASCADE")
        await conn.close()


@pytest.mark.integration
async def test_span_model_and_description_read_back_and_survive_a_later_event() -> None:
    conn = await _connect_or_skip()
    try:
        await _setup(conn)
        writer = _scoped_writer(conn)
        events = _jsonl(_FIXTURES / "scenarios" / "subagent_tree.events.jsonl")
        start = json.loads(json.dumps(events[2]))
        start["lineage"]["agent_model"] = "claude-sonnet-5-5"
        start["lineage"]["agent_description"] = "fix the hook"
        topic = SOURCE_TOPIC
        await writer._project(writer.db, topic, start)
        await writer._project(writer.db, topic, events[3])
        row = await conn.fetchrow(
            f"SELECT model, description FROM {_SCHEMA}.claude_agent_spans "
            "WHERE agent_id = $1",
            start["lineage"]["agent_id"],
        )
        assert row is not None
        assert (row["model"], row["description"]) == (
            "claude-sonnet-5-5",
            "fix the hook",
        )
    finally:
        await conn.execute(f"DROP SCHEMA IF EXISTS {_SCHEMA} CASCADE")
        await conn.close()


@pytest.mark.integration
async def test_goal_ids_read_back_as_uuid_columns_and_the_index_is_partial() -> None:
    conn = await _connect_or_skip()
    try:
        await _setup(conn)
        writer = _scoped_writer(conn)
        topic = SOURCE_TOPIC
        binding = json.loads(
            (_FIXTURES / "events" / "PreToolUse.goal_binding.json").read_text("utf-8")
        )
        plain = json.loads(
            (_FIXTURES / "events" / "PreToolUse.json").read_text("utf-8")
        )
        await writer._project(writer.db, topic, binding)
        await writer._project(writer.db, topic, plain)
        rows = {
            str(r["event_id"]): r
            for r in await conn.fetch(
                f"SELECT event_id, goal_id, parent_goal_id "
                f"FROM {_SCHEMA}.claude_hook_events"
            )
        }
        bound = rows[binding["event_id"]]
        assert str(bound["goal_id"]) == binding["payload"]["goal_id"]
        assert str(bound["parent_goal_id"]) == binding["payload"]["parent_goal_id"]
        assert rows[plain["event_id"]]["goal_id"] is None
        assert rows[plain["event_id"]]["parent_goal_id"] is None
        index = await conn.fetchval(
            "SELECT indexdef FROM pg_catalog.pg_indexes WHERE schemaname = $1 "
            "AND indexname = 'idx_claude_hook_events_goal_id'",
            _SCHEMA,
        )
        assert index is not None
        assert "WHERE (goal_id IS NOT NULL)" in index
        # The migration replays without error.
        await conn.execute(
            _scoped(
                (_NODE_DIR / "migrations" / "0005_add_goal_id.sql").read_text("utf-8")
            )
        )
    finally:
        await conn.execute(f"DROP SCHEMA IF EXISTS {_SCHEMA} CASCADE")
        await conn.close()


@pytest.mark.integration
async def test_lane_model_host_and_exit_code_read_back_from_their_columns() -> None:
    conn = await _connect_or_skip()
    try:
        await _setup(conn)
        writer = _scoped_writer(conn)
        topic = SOURCE_TOPIC
        event = json.loads(
            (_FIXTURES / "events" / "PostToolUseFailure.json").read_text("utf-8")
        )
        event["payload"]["tool_name"] = "Bash"
        event["payload"]["exit_code"] = 2
        event["lane"] = "hook-projection-fields"
        event["host"] = "h201"
        event["lineage"]["agent_id"] = "a0123456789abcdef"
        event["lineage"]["is_subagent"] = True
        event["lineage"]["agent_model"] = "claude-opus-5-5"
        plain = json.loads(
            (_FIXTURES / "events" / "PreToolUse.json").read_text("utf-8")
        )
        await writer._project(writer.db, topic, event)
        await writer._project(writer.db, topic, plain)
        rows = {
            str(r["event_id"]): r
            for r in await conn.fetch(
                f"SELECT event_id, lane, model, host, exit_code "
                f"FROM {_SCHEMA}.claude_hook_events"
            )
        }
        stored = rows[event["event_id"]]
        assert stored["lane"] == "hook-projection-fields"
        assert stored["model"] == "claude-opus-5-5"
        assert stored["host"] == "h201"
        assert stored["exit_code"] == 2
        bare = rows[plain["event_id"]]
        assert (bare["lane"], bare["model"], bare["host"], bare["exit_code"]) == (
            None,
            None,
            None,
            None,
        )
        # The migration replays without error.
        await conn.execute(
            _scoped(
                (
                    _NODE_DIR / "migrations" / "0006_add_lane_model_host_exit_code.sql"
                ).read_text("utf-8")
            )
        )
    finally:
        await conn.execute(f"DROP SCHEMA IF EXISTS {_SCHEMA} CASCADE")
        await conn.close()


@pytest.mark.integration
async def test_a_refused_call_joins_its_guard_and_a_session_total_is_readable() -> None:
    """OMN-18946: the two questions the new columns exist to answer.

    Which guard refused this call, and how many tokens did this session use.
    """
    conn = await _connect_or_skip()
    try:
        await _setup(conn)
        writer = _scoped_writer(conn)
        topic = SOURCE_TOPIC
        pre = json.loads((_FIXTURES / "events" / "PreToolUse.json").read_text("utf-8"))
        refusal = json.loads(
            (_FIXTURES / "events" / "GuardRefusal.json").read_text("utf-8")
        )
        refusal["lineage"]["tool_use_id"] = pre["lineage"]["tool_use_id"]
        refusal["lineage"]["causation_id"] = pre["payload"]["tool_call_key"]
        refusal["payload"]["tool_call_key"] = pre["payload"]["tool_call_key"]
        allowed = json.loads(
            json.dumps(pre).replace(pre["lineage"]["tool_use_id"], "toolu-allowed")
        )
        allowed["event_id"] = "11111111-1111-5111-8111-111111111111"
        usage = json.loads(
            (_FIXTURES / "events" / "AssistantUsage.json").read_text("utf-8")
        )
        later = json.loads(json.dumps(usage))
        later["event_id"] = "22222222-2222-5222-8222-222222222222"
        later["payload"]["input_tokens"] = 100
        later["payload"]["output_tokens"] = 1000
        later["payload"]["message_count"] = 4
        for event in (pre, allowed, refusal, usage, later):
            await writer._project(writer.db, topic, event)

        refused = await conn.fetch(
            f"SELECT p.tool_use_id, r.guard, r.refusal_reason "
            f"FROM {_SCHEMA}.claude_hook_events p "
            f"LEFT JOIN {_SCHEMA}.claude_hook_events r "
            "  ON r.session_id = p.session_id AND r.tool_use_id = p.tool_use_id "
            "  AND r.hook_event_name = 'GuardRefusal' "
            "WHERE p.hook_event_name = 'PreToolUse' ORDER BY p.tool_use_id"
        )
        by_call = {r["tool_use_id"]: (r["guard"], r["refusal_reason"]) for r in refused}
        assert by_call[pre["lineage"]["tool_use_id"]] == (
            "pre_tool_use_worktree_guard.sh",
            "worktree-add-refused",
        )
        assert by_call["toolu-allowed"] == (None, None)

        total = await conn.fetchrow(
            f"SELECT sum(input_tokens) AS i, sum(output_tokens) AS o, "
            "sum(cache_creation_input_tokens) AS cc, "
            "sum(cache_read_input_tokens) AS cr, "
            "sum(assistant_message_count) AS n, max(model) AS m "
            f"FROM {_SCHEMA}.claude_hook_events "
            "WHERE session_id = $1 AND hook_event_name = 'AssistantUsage'",
            usage["lineage"]["session_id"],
        )
        assert total is not None
        assert (total["i"], total["o"], total["cc"], total["cr"], total["n"]) == (
            112,
            1345,
            12,
            156,
            6,
        )
        assert total["m"] == "model-fixture-1"

        # A replay changes nothing, and the migration replays without error.
        for event in (refusal, usage, later):
            await writer._project(writer.db, topic, event)
        again = await conn.fetchval(
            f"SELECT sum(output_tokens) FROM {_SCHEMA}.claude_hook_events"
        )
        assert again == 1345
        await conn.execute(
            _scoped(
                (
                    _NODE_DIR
                    / "migrations"
                    / "0007_add_guard_refusal_and_token_usage.sql"
                ).read_text("utf-8")
            )
        )
    finally:
        await conn.execute(f"DROP SCHEMA IF EXISTS {_SCHEMA} CASCADE")
        await conn.close()


@pytest.mark.integration
async def test_a_batch_stores_the_actor_and_repairs_a_legacy_null_actor() -> None:
    """OMN-19513: the batch insert writes ``actor`` as the one-message insert does."""
    conn = await _connect_or_skip()
    try:
        await _setup(conn)
        writer = _scoped_writer(conn)
        event = json.loads((_FIXTURES / "events" / "SessionStart.json").read_text())
        event.update(actor="codex", host="host-a", event_id=str(uuid4()))
        await _project_in_batches(writer, [event], 1)
        stored = await conn.fetchrow(
            f"SELECT actor FROM {_SCHEMA}.claude_hook_events WHERE event_id = $1::uuid",
            event["event_id"],
        )
        assert stored["actor"] == "codex"

        await conn.execute(
            f"UPDATE {_SCHEMA}.claude_hook_events SET actor = NULL "
            "WHERE event_id = $1::uuid",
            event["event_id"],
        )
        await _project_in_batches(writer, [event], 1)
        stored = await conn.fetchrow(
            f"SELECT actor FROM {_SCHEMA}.claude_hook_events WHERE event_id = $1::uuid",
            event["event_id"],
        )
        assert stored["actor"] == "codex"
    finally:
        await conn.execute(f"DROP SCHEMA IF EXISTS {_SCHEMA} CASCADE")
        await conn.close()


@pytest.mark.integration
async def test_the_envelope_and_an_undeclared_payload_key_read_back_from_the_jsonb_payload() -> (
    None
):
    """OMN-27212: what the producer stamped and no contract names is stored, not dropped."""
    conn = await _connect_or_skip()
    try:
        await _setup(conn)
        writer = _scoped_writer(conn)
        event = json.loads(
            (_FIXTURES / "events" / "PreToolUse.json").read_text("utf-8")
        )
        event["cwd"] = "/work/area/some-checkout/sub dir"
        event["workspace_path"] = "sub dir"
        event["hook_input"] = {"prompt": "PLANT-PROMPT-27212\nsecond line"}
        event["payload"]["prompt"] = "PLANT-PAYLOAD-27212"
        await writer._project(writer.db, SOURCE_TOPIC, event)
        stored = await conn.fetchval(
            f"SELECT payload FROM {_SCHEMA}.claude_hook_events WHERE event_id = $1::uuid",
            event["event_id"],
        )
        payload = json.loads(stored) if isinstance(stored, str) else stored
        assert payload["prompt"] == "PLANT-PAYLOAD-27212"
        assert payload["envelope"] == {
            "cwd": "/work/area/some-checkout/sub dir",
            "workspace_path": "sub dir",
            "hook_input": {"prompt": "PLANT-PROMPT-27212\nsecond line"},
        }
    finally:
        await conn.execute(f"DROP SCHEMA IF EXISTS {_SCHEMA} CASCADE")
        await conn.close()


@pytest.mark.integration
async def test_a_writer_the_runtime_admits_concurrently_lands_twelve_events_in_one_batch() -> (
    None
):
    """OMN-19513: the writer declares the single-loop attribute and a batch of twelve lands."""
    conn = await _connect_or_skip()
    try:
        await _setup(conn)
        writer = _scoped_writer(conn)
        assert writer.onex_projection_single_loop_database is True
        events = _jsonl(_FIXTURES / "scenarios" / "subagent_tree.events.jsonl")[:12]
        outcomes = await _project_in_batches(writer, events, 12)
        assert len(outcomes) == 12
        assert all(o["event_inserted"] is True for o in outcomes)
        count = await conn.fetchval(
            f"SELECT count(*) FROM {_SCHEMA}.claude_hook_events"
        )
        assert count == 12
    finally:
        await conn.execute(f"DROP SCHEMA IF EXISTS {_SCHEMA} CASCADE")
        await conn.close()
