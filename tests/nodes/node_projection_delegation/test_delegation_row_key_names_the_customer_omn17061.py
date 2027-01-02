# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28615: a delegation row and its key are the pair of tenant and run number.

Two tenants send a terminal with the same correlation_id. Each must keep its own
row, on real Postgres with this node's full migration set, through the real
``project_event()``, for a login the row rule binds and for one it does not.

The database is the ``INTEGRATION_POSTGRES_*`` one when its password is set, and
otherwise a disposable native cluster. A host with neither FAILS rather than
skips: a skipped proof exits 0 although it proved nothing.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import asyncpg
import pytest

from omnimarket.events.delegation_judge_verdict import (
    EnumDelegationJudgeVerdict,
    build_delegation_judge_verdict_event,
)
from omnimarket.nodes.node_projection_delegation.handlers.handler_delegation import (
    DelegationProjectionRunner,
)
from omnimarket.projection import runner as runner_module
from omnimarket.projection.envelope import unwrap_envelope
from omnimarket.projection.runner import MessageMeta
from omnimarket.projection.snapshot_publisher import encode_snapshot_delta
from omnimarket.projection.sqlite_database import SqliteDatabaseAdapter
from tests.test_omn15909_real_postgres_projection_write_path_gate import (
    _MIGRATIONS_DIR,
    _real_delegation_completed_payload,
    _test_schema_safe_sql,
)
from tests.test_omn20162_backend_id_and_host_real_postgres import (
    _runner,
    dsn,
    local_postgres,
)
from tests.unit.projection.test_delegation_backend_id_and_host_omn20162 import (
    _skill_terminal,
)

__all__ = ["dsn", "local_postgres"]

_TENANT_A = "91c74442-1233-4c97-b191-911a10346fdf"
_TENANT_B = "79afa726-3852-464f-b7a4-d4b8b9c75ee7"
# The two tenants' wire identities; the writer maps each slug to its UUID.
_SLUG_A = "beta-business-proof"
_SLUG_B = "beta-gateway-canary-79afa7263852"
_SELECT = (
    "SELECT tenant_id::text AS tenant_id, response_text FROM delegation_events "
    "WHERE correlation_id = $1 ORDER BY response_text"
)
_ROW_KEY_STEP = "0074_delegation_events_row_key_tenant_correlation.sql"
_OLD_KEY_STEP = "0075_delegation_events_row_key_drop_run_only.sql"
_INDEXES = """
    SELECT i.indisunique, array_agg(a.attname::text ORDER BY k.ord) AS columns
    FROM pg_index i
    CROSS JOIN unnest(i.indkey::int2[]) WITH ORDINALITY AS k(attnum, ord)
    JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = k.attnum
    WHERE i.indrelid = 'delegation_events'::regclass
    GROUP BY i.indexrelid, i.indisunique
"""


def _terminal(tenant: str, correlation_id: str, response: str) -> dict[str, Any]:
    payload = _skill_terminal([])
    payload.update(tenant_id=tenant, correlation_id=correlation_id, response=response)
    return payload


def _meta(offset: int, correlation_id: str) -> MessageMeta:
    return MessageMeta(partition=0, offset=offset, fallback_id=correlation_id)


@asynccontextmanager
async def _bound_login(
    runner: DelegationProjectionRunner,
    admin: asyncpg.Connection,
    schema: str,
    dsn_url: str | None,
) -> AsyncIterator[None]:
    """Make the runner write as a role that row-level security binds."""
    role = f"omn28615_writer_{uuid4().hex[:12]}"
    await admin.execute(f"CREATE ROLE {role} NOLOGIN NOSUPERUSER NOBYPASSRLS")
    await admin.execute(f"GRANT USAGE ON SCHEMA {schema} TO {role}")
    await admin.execute(f"GRANT ALL ON ALL TABLES IN SCHEMA {schema} TO {role}")
    await admin.execute(f"GRANT ALL ON ALL SEQUENCES IN SCHEMA {schema} TO {role}")
    adapter: Any = runner.db
    superuser_pool = adapter._pool
    bound = await asyncpg.create_pool(
        dsn_url or superuser_pool._connect_args[0],
        min_size=1,
        max_size=3,
        server_settings={"search_path": f"{schema},public", "role": role},
    )
    adapter._pool = bound
    try:
        yield
    finally:
        adapter._pool = superuser_pool
        await bound.close()
        await admin.execute(f"DROP OWNED BY {role}")
        await admin.execute(f"DROP ROLE {role}")


@pytest.mark.integration
@pytest.mark.parametrize("bound", [True, False], ids=["bound", "unbound"])
async def test_two_tenants_with_one_run_number_keep_two_rows(
    dsn: str | None, bound: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    cid = str(uuid4())
    published: list[tuple[Any, dict[str, Any]]] = []
    source_ids: set[str] = set()

    async with _runner(dsn) as (runner, admin, schema):
        real_publish = runner.publish_snapshot_delta

        async def record(exposure: Any, **kwargs: Any) -> bool:
            if exposure.table == "delegation_events":
                published.append((exposure, kwargs["row"]))
                source_ids.add(kwargs["source_event_id"])
            return await real_publish(exposure, **kwargs)

        monkeypatch.setattr(runner, "publish_snapshot_delta", record)
        login = _bound_login(runner, admin, schema, dsn) if bound else _no_change()
        async with login:
            topic = runner._topic_delegate_skill_completed
            for offset, (tenant, text) in enumerate(
                [(_SLUG_A, "a-first"), (_SLUG_B, "b-first"), (_SLUG_A, "a-again")]
            ):
                assert await runner.project_event(
                    topic, _terminal(tenant, cid, text), _meta(offset, cid)
                )
            stored = await runner._stored_tenant_run(cid, _TENANT_B)
            assert [r["response_text"] for r in stored] == ["b-first"]
        rows = [dict(r) for r in await admin.fetch(_SELECT, cid)]

    assert rows == [
        {"tenant_id": _TENANT_A, "response_text": "a-again"},
        {"tenant_id": _TENANT_B, "response_text": "b-first"},
    ]
    keys: dict[str, set[bytes]] = {}
    for exposure, row in published:
        message = encode_snapshot_delta(
            exposure,
            op="upsert",
            row=row,
            source_event_id=cid,
            source_topic="t",
            source_partition=0,
            source_offset=0,
            observed_at="2026-01-01T00:00:00+00:00",
        )
        assert message is not None
        keys.setdefault(exposure.topic, set()).add(message.key)
    assert keys, "no per-row snapshot was published"
    assert all(len(found) == 2 for found in keys.values()), keys
    assert source_ids == {cid}


@asynccontextmanager
async def _no_change() -> AsyncIterator[None]:
    yield


def test_the_local_store_takes_the_pair_as_its_conflict_target(tmp_path: Any) -> None:
    store = SqliteDatabaseAdapter(tmp_path / "evidence.db")
    key = "tenant_id,correlation_id"
    row: dict[str, object] = {
        "tenant_id": _TENANT_A,
        "correlation_id": str(uuid4()),
        "task_type": "test",
        "delegated_to": "local",
        "response_text": "first",
    }
    assert store.upsert("delegation_events", key, row)
    assert store.upsert("delegation_events", key, {**row, "response_text": "again"})
    stored = store.query("delegation_events", {"correlation_id": row["correlation_id"]})
    assert [r["response_text"] for r in stored] == ["again"]


def _delivery(tenant: str, payload: dict[str, Any]) -> dict[str, Any]:
    """One event as the runner receives it: the payload plus its envelope."""
    unwrapped = unwrap_envelope(_wire_value(tenant, payload))
    assert unwrapped is not None
    return unwrapped


def _wire_value(tenant: str, payload: dict[str, Any]) -> bytes:
    """One event as the bus holds it."""
    record = {
        "payload": payload,
        "envelope_id": str(uuid4()),
        "correlation_id": payload["correlation_id"],
        "envelope_timestamp": datetime.now(UTC).isoformat(),
        "tenant_id": tenant,
    }
    return json.dumps(record).encode("utf-8")


@pytest.mark.integration
@pytest.mark.parametrize("bound", [True, False], ids=["bound", "unbound"])
async def test_a_rung_verdict_is_judged_against_its_own_tenants_row(
    dsn: str | None, bound: bool
) -> None:
    """A tenant with no stored run gets no row from another tenant's run."""
    cid = str(uuid4())
    verdict = {
        "correlation_id": cid,
        "passed": True,
        "fail_category": "pass",
        "quality_score": 1.0,
        "failure_reasons": [],
        "fallback_recommended": False,
        "score_source": "deterministic_acceptance",
        "actual_score": 1.0,
    }

    async with _runner(dsn) as (runner, admin, schema):
        login = _bound_login(runner, admin, schema, dsn) if bound else _no_change()
        async with login:
            assert await runner.project_event(
                runner._topic_delegate_skill_completed,
                _terminal(_SLUG_A, cid, "a-first"),
                _meta(0, cid),
            )
            # Blank, so a verdict that reads this row has a column to fill.
            await admin.execute(
                "UPDATE delegation_events SET score_source = NULL "
                "WHERE correlation_id = $1",
                cid,
            )
            topic = runner._topic_quality_gate_result
            assert topic
            assert await runner.project_event(
                topic, _delivery(_SLUG_B, verdict), _meta(1, cid)
            )
        rows = await admin.fetch(
            "SELECT tenant_id::text AS tenant_id, score_source "
            "FROM delegation_events WHERE correlation_id = $1",
            cid,
        )

    assert [dict(r) for r in rows] == [{"tenant_id": _TENANT_A, "score_source": None}]


@pytest.mark.integration
@pytest.mark.parametrize("bound", [True, False], ids=["bound", "unbound"])
@pytest.mark.parametrize(
    "sender_has_a_run", [True, False], ids=["sender-stored", "sender-absent"]
)
async def test_a_judge_verdict_is_filed_under_its_sender_only(
    dsn: str | None,
    bound: bool,
    sender_has_a_run: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cid = uuid4()
    refused: list[str] = []
    event = build_delegation_judge_verdict_event(
        correlation_id=cid,
        task_type="research",
        judge_model="judge-model",
        judge_model_version="v1",
        judge_provider="zai",
        rubric_id="rubric-1",
        rubric_hash="sha256:" + "a" * 64,
        prompt="prompt text",
        judged_input="input text",
        temperature=0.0,
        judge_node_version="1.0.0",
        reasoning="reasoning text",
        verdict=EnumDelegationJudgeVerdict.PASS,
        actual_score=0.9,
    )

    async with _runner(dsn) as (runner, admin, schema):

        async def record(data: Any, reason: str, meta: Any = None) -> bool:
            refused.append(reason)
            return True

        monkeypatch.setattr(runner, "_route_malformed_to_dlq", record)
        login = _bound_login(runner, admin, schema, dsn) if bound else _no_change()
        async with login:
            senders = [_SLUG_A, _SLUG_B] if sender_has_a_run else [_SLUG_A]
            for offset, tenant in enumerate(senders):
                assert await runner.project_event(
                    runner._topic_delegate_skill_completed,
                    _terminal(tenant, str(cid), "answer"),
                    _meta(offset, str(cid)),
                )
            assert await runner.project_event(
                runner._topic_judge_verdict,
                _delivery(_SLUG_B, event.model_dump(mode="json")),
                _meta(2, str(cid)),
            )
        filed = await admin.fetch(
            "SELECT tenant_id::text AS tenant_id "
            "FROM delegation_judge_verdict_events WHERE correlation_id = $1",
            str(cid),
        )

    expected = [_TENANT_B] if sender_has_a_run else []
    assert [r["tenant_id"] for r in filed] == expected
    assert len(refused) == (0 if sender_has_a_run else 1), refused


def _schema_step(
    schema: str, folder: str = "migrations", step: str = _ROW_KEY_STEP
) -> str:
    """This change's schema step (or its way back), pointed at the test's schema."""
    raw = (_MIGRATIONS_DIR.parent / folder / step).read_text(encoding="utf-8")
    return _test_schema_safe_sql(raw).replace("public.%I", f"{schema}.%I")


@pytest.mark.integration
@pytest.mark.parametrize("bound", [True, False], ids=["bound", "unbound"])
async def test_a_sparse_terminal_is_folded_with_its_own_tenants_run_only(
    dsn: str | None, bound: bool
) -> None:
    """What a tenant's terminal leaves out is filled from that tenant's run alone.

    The same sparse terminal is stored under two numbers nobody else has. Columns
    that differ between those two rows vary per run; every other column of the row
    under the shared number must equal theirs.
    """

    def completed(tenant: str, cid: str, *, sparse: bool) -> dict[str, Any]:
        payload = _real_delegation_completed_payload(
            correlation_id=cid, tenant_id=tenant
        )
        payload.update(content="a answer", prompt_text="a prompt")
        if sparse:
            for key in ("content", "prompt_text", "context_pack_hash"):
                del payload[key]
            payload.update(prompt_tokens=0, completion_tokens=0, latency_ms=0)
        return payload

    shared, first, second = (str(uuid4()) for _ in range(3))
    async with _runner(dsn) as (runner, admin, schema):
        login = _bound_login(runner, admin, schema, dsn) if bound else _no_change()
        async with login:
            topic = runner._topic_delegation_completed
            sent = [(_SLUG_A, shared)]
            sent += [(_SLUG_B, cid) for cid in (first, second, shared)]
            for offset, (tenant, cid) in enumerate(sent):
                payload = completed(tenant, cid, sparse=tenant == _SLUG_B)
                assert await runner.project_event(topic, payload, _meta(offset, cid))
        rows = {
            (str(r["tenant_id"]), r["correlation_id"]): dict(r)
            for r in await admin.fetch("SELECT * FROM delegation_events")
        }

    assert rows[_TENANT_A, shared]["prompt_text"] == "a prompt"
    alone, again = rows[_TENANT_B, first], rows[_TENANT_B, second]
    steady = {key for key in alone if alone[key] == again[key]}
    assert {"prompt_text", "response_text", "tokens_input"} <= steady
    stored = rows[_TENANT_B, shared]
    assert {k: stored[k] for k in steady} == {k: alone[k] for k in steady}


async def _write_on_present_key(
    runner: DelegationProjectionRunner, cid: str
) -> list[dict[str, Any]]:
    """The runner's own async upsert, on the key it used before this change."""
    return await runner._dynamic_upsert(
        table="delegation_events",
        conflict_key="correlation_id",
        row={
            "tenant_id": _TENANT_A,
            "correlation_id": cid,
            "task_type": "research",
            "delegated_to": "local",
            "timestamp": datetime.now(UTC),
        },
        tenant=_TENANT_A,
    )


@pytest.mark.integration
@pytest.mark.parametrize(
    "schema_state", ["first step", "both steps"], ids=["first-step", "both-steps"]
)
@pytest.mark.parametrize(
    "writer_kind", ["present-key writer", "pair writer"], ids=["present-key", "pair"]
)
async def test_the_writers_and_the_schema_steps_go_together(
    dsn: str | None, writer_kind: str, schema_state: str
) -> None:
    """Each writer stores its row while the key it upserts on is in place.

    The first step adds the pair's unique index and keeps the present unique
    key, so a writer on either key stores its row. Once the later step takes
    the present key away, only the pair writer's statement still runs.
    """
    cid = str(uuid4())
    async with _runner(dsn) as (runner, admin, schema):
        if schema_state == "first step":
            await admin.execute(_schema_step(schema, "rollback", _OLD_KEY_STEP))

        if writer_kind == "present-key writer":
            if schema_state == "both steps":
                with pytest.raises(asyncpg.InvalidColumnReferenceError):
                    await _write_on_present_key(runner, cid)
                assert await admin.fetch(_SELECT, cid) == []
                return
            await _write_on_present_key(runner, cid)
            # The present unique key still holds: the same tenant and number
            # again takes its DO UPDATE arm and leaves the one row.
            await _write_on_present_key(runner, cid)
        else:
            assert await runner.project_event(
                runner._topic_delegate_skill_completed,
                _terminal(_SLUG_A, cid, "a"),
                _meta(0, cid),
            )
        assert len(await admin.fetch(_SELECT, cid)) == 1


@pytest.mark.integration
async def test_the_rollback_of_the_first_step_drops_only_the_added_index(
    dsn: str | None,
) -> None:
    """The way back drops the pair's index and keeps the present unique key.

    The pair writer is refused while the index is gone, and the first step is
    safe to run again, so running it back restores that writer's row.
    """
    cid = str(uuid4())
    async with _runner(dsn) as (runner, admin, schema):
        await admin.execute(_schema_step(schema, "rollback"))
        with pytest.raises(asyncpg.InvalidColumnReferenceError):
            await runner.project_event(
                runner._topic_delegate_skill_completed,
                _terminal(_SLUG_A, cid, "a"),
                _meta(0, cid),
            )
        assert await admin.fetch(_SELECT, cid) == []

        await admin.execute(_schema_step(schema))
        await admin.execute(_schema_step(schema))
        assert await runner.project_event(
            runner._topic_delegate_skill_completed,
            _terminal(_SLUG_A, cid, "a"),
            _meta(0, cid),
        )
        assert len(await admin.fetch(_SELECT, cid)) == 1


@pytest.mark.integration
@pytest.mark.parametrize("holders", [1, 2], ids=["one-holder", "two-holders"])
async def test_a_judge_verdict_with_no_sender_needs_one_tenant_behind_the_number(
    dsn: str | None, holders: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With no sender named, a number two tenants hold files the verdict under neither."""
    cid = str(uuid4())
    refused: list[str] = []
    event = build_delegation_judge_verdict_event(
        correlation_id=uuid4(),
        task_type="research",
        judge_model="judge-model",
        judge_model_version="v1",
        judge_provider="zai",
        rubric_id="rubric-1",
        rubric_hash="sha256:" + "a" * 64,
        prompt="prompt text",
        judged_input="input text",
        temperature=0.0,
        judge_node_version="1.0.0",
        reasoning="reasoning text",
        verdict=EnumDelegationJudgeVerdict.PASS,
        actual_score=0.9,
    ).model_dump(mode="json")
    verdict = _delivery(_SLUG_A, {**event, "correlation_id": cid})
    del verdict["_envelope"]["tenant_id"]

    async with _runner(dsn) as (runner, admin, _schema):

        async def record(data: Any, reason: str, meta: Any = None) -> bool:
            refused.append(reason)
            return True

        monkeypatch.setattr(runner, "_route_malformed_to_dlq", record)
        for offset, tenant in enumerate([_SLUG_A, _SLUG_B][:holders]):
            assert await runner.project_event(
                runner._topic_delegate_skill_completed,
                _terminal(tenant, cid, "answer"),
                _meta(offset, cid),
            )
        assert await runner.project_event(
            runner._topic_judge_verdict, verdict, _meta(2, cid)
        )
        filed = await admin.fetch(
            "SELECT tenant_id::text AS tenant_id "
            "FROM delegation_judge_verdict_events WHERE correlation_id = $1",
            cid,
        )

    assert [r["tenant_id"] for r in filed] == ([_TENANT_A] if holders == 1 else [])
    assert len(refused) == (0 if holders == 1 else 1), refused


class _Record:
    def __init__(self, topic: str, offset: int, value: bytes) -> None:
        self.topic, self.partition = topic, 0
        self.offset, self.value = offset, value


class _OnePartition:
    """Stands in for the broker: one partition, read from its committed offset."""

    def __init__(self, records: list[_Record], stop: Callable[[], None]) -> None:
        self.records, self.committed, self._stop = records, 0, stop
        self._position = 0

    async def start(self) -> None:
        self._position = self.committed

    async def stop(self) -> None:
        return None

    async def commit(self, offsets: dict[Any, int]) -> None:
        (self.committed,) = offsets.values()

    def __aiter__(self) -> _OnePartition:
        return self

    async def __anext__(self) -> _Record:
        if self._position == len(self.records):
            self._stop()
            raise StopAsyncIteration
        self._position += 1
        return self.records[self._position - 1]


@pytest.mark.integration
@pytest.mark.parametrize("bound", [True, False], ids=["bound", "unbound"])
async def test_the_consume_loop_stores_and_commits_past_a_shared_run_number(
    dsn: str | None, bound: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Through ``run()``: a second tenant's equal number holds back no record."""
    shared, other = str(uuid4()), str(uuid4())

    async with _runner(dsn) as (runner, admin, schema):
        topic = runner._topic_delegate_skill_completed
        sent = [(_SLUG_A, shared), (_SLUG_B, shared), (_SLUG_A, other)]
        partition = _OnePartition(
            [
                _Record(topic, n, _wire_value(tenant, _terminal(tenant, cid, "answer")))
                for n, (tenant, cid) in enumerate(sent)
            ],
            lambda: setattr(runner, "_shutdown_requested", True),
        )

        async def nothing() -> None:
            return None

        monkeypatch.setattr(
            runner_module, "AIOKafkaConsumer", lambda *_args, **_kwargs: partition
        )
        monkeypatch.setattr(
            type(runner), "kafka_bootstrap_servers", property(lambda _: "stub:9092")
        )
        monkeypatch.setattr(runner_module, "MAX_RETRY_ATTEMPTS", 2)
        monkeypatch.setattr(runner_module, "RETRY_BASE_DELAY", 0.0)
        monkeypatch.setattr(runner, "_connect_standalone_databases", nothing)
        monkeypatch.setattr(runner, "_close_standalone_databases", nothing)
        monkeypatch.setattr(runner, "_ensure_producer", nothing)
        monkeypatch.setattr(runner, "_start_health_server_if_configured", lambda: None)
        login = _bound_login(runner, admin, schema, dsn) if bound else _no_change()
        async with login:
            await runner.run()
        stored = {
            (str(r["tenant_id"]), r["correlation_id"])
            for r in await admin.fetch(
                "SELECT tenant_id::text AS tenant_id, correlation_id "
                "FROM delegation_events"
            )
        }

    assert partition.committed == len(sent)
    assert stored == {(_TENANT_A, shared), (_TENANT_B, shared), (_TENANT_A, other)}


async def _row_key_indexes(admin: asyncpg.Connection) -> set[tuple[bool, str]]:
    """Each index that starts at the run number or the pair, as (unique, columns)."""
    named = {
        (r["indisunique"], ",".join(r["columns"])) for r in await admin.fetch(_INDEXES)
    }
    return {i for i in named if i[1] in {"correlation_id", "tenant_id,correlation_id"}}


_KEYS = """
    SELECT 'constraint ' || conname AS name FROM pg_constraint
    WHERE conrelid = $1::text::regclass
    UNION
    SELECT 'index ' || c.relname FROM pg_index i
    JOIN pg_class c ON c.oid = i.indexrelid
    WHERE i.indrelid = $1::text::regclass
"""


async def _key_names(conn: asyncpg.Connection, schema: str) -> set[str]:
    """Every constraint and index of the schema's delegation_events, by name."""
    rows = await conn.fetch(_KEYS, f"{schema}.delegation_events")
    return {r["name"] for r in rows}


@pytest.mark.integration
async def test_the_second_step_takes_only_unique_keys_on_the_number_alone(
    dsn: str | None,
) -> None:
    """Both forms of the run-only key go, under any name; every other key stays."""
    async with _runner(dsn) as (_, admin, schema):
        await admin.execute(_schema_step(schema, "rollback", _OLD_KEY_STEP))
        await admin.execute(
            "CREATE UNIQUE INDEX legacy_run_number ON delegation_events (correlation_id);"
            "CREATE INDEX legacy_lookup ON delegation_events (correlation_id);"
            "CREATE UNIQUE INDEX number_first ON delegation_events (correlation_id, id);"
            "ALTER TABLE delegation_events"
            " ADD CONSTRAINT number_and_id UNIQUE (correlation_id, id),"
            " ADD CONSTRAINT number_checked CHECK (correlation_id <> '')"
        )
        before = await _key_names(admin, schema)
        await admin.execute(_schema_step(schema, step=_OLD_KEY_STEP))
        after = await _key_names(admin, schema)
        await admin.execute(_schema_step(schema, step=_OLD_KEY_STEP))
        assert await _key_names(admin, schema) == after
        lookup = await admin.fetchval(
            "SELECT indexdef FROM pg_indexes WHERE schemaname = $1 AND indexname = $2",
            schema,
            "idx_delegation_events_correlation_id",
        )

    assert lookup.endswith("USING btree (correlation_id)")
    assert before - after == {
        "constraint delegation_events_correlation_id_key",
        "index delegation_events_correlation_id_key",
        "index legacy_run_number",
    }
    assert after - before == {"index idx_delegation_events_correlation_id"}


def _as_psql_sends(sql: str) -> list[str]:
    """A schema file split into the statements ``psql -f`` sends one at a time."""
    body = "\n".join(
        line for line in sql.splitlines() if not line.lstrip().startswith("--")
    )
    statements: list[str] = []
    current = ""
    for number, part in enumerate(body.split("$$")):
        if number % 2:
            current += f"$${part}$$"
            continue
        *ended, tail = part.split(";")
        for piece in ended:
            statements.append((current + piece).strip())
            current = ""
        current += tail
    return statements


@pytest.mark.integration
@pytest.mark.parametrize("folder", ["migrations", "rollback"])
async def test_the_second_step_and_its_way_back_are_one_transaction_each(
    dsn: str | None, folder: str
) -> None:
    """Sent one statement at a time, nothing is changed until the file commits."""
    async with _runner(dsn) as (runner, admin, schema):
        if folder == "migrations":
            await admin.execute(_schema_step(schema, "rollback", _OLD_KEY_STEP))
        adapter: Any = runner.db
        observer = await asyncpg.connect(dsn or adapter._pool._connect_args[0])
        try:
            before = await _key_names(observer, schema)
            *held, commit = _as_psql_sends(_schema_step(schema, folder, _OLD_KEY_STEP))
            for statement in held:
                await admin.execute(statement)
            assert await _key_names(observer, schema) == before
            assert commit == "COMMIT"
            await admin.execute(commit)
            assert await _key_names(observer, schema) != before
        finally:
            await observer.close()


@pytest.mark.integration
@pytest.mark.parametrize("lookup", ["present", "absent"])
async def test_the_way_back_of_the_second_step_restores_the_first_step_keys(
    dsn: str | None, lookup: str
) -> None:
    """With one row per number the key returns and no plain index is left."""
    async with _runner(dsn) as (_, admin, schema):
        if lookup == "absent":
            await admin.execute("DROP INDEX idx_delegation_events_correlation_id")
        await admin.execute(_schema_step(schema, "rollback", _OLD_KEY_STEP))
        assert await _row_key_indexes(admin) == {
            (True, "correlation_id"),
            (True, "tenant_id,correlation_id"),
        }


@pytest.mark.integration
async def test_the_way_back_of_the_second_step_needs_one_row_per_number(
    dsn: str | None,
) -> None:
    """With one number on two rows the way back changes nothing."""
    cid = str(uuid4())
    async with _runner(dsn) as (runner, admin, schema):
        topic = runner._topic_delegate_skill_completed
        for offset, tenant in enumerate([_SLUG_A, _SLUG_B]):
            terminal = _terminal(tenant, cid, "answer")
            assert await runner.project_event(topic, terminal, _meta(offset, cid))
        with pytest.raises(asyncpg.UniqueViolationError):
            await admin.execute(_schema_step(schema, "rollback", _OLD_KEY_STEP))
        await admin.execute("ROLLBACK")
        assert len(await admin.fetch(_SELECT, cid)) == 2
        assert (True, "tenant_id,correlation_id") in await _row_key_indexes(admin)
