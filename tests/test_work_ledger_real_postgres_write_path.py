# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-19513: real-Postgres write-path gate for the work-ledger projection.

A database double accepts a bound parameter of any Python type: an ISO ``str``
binds as "successfully" as a ``datetime`` into a ``TIMESTAMPTZ`` column. Only a
real Postgres connection enforces column types through asyncpg's extended query
protocol (the OMN-15905 defect class). So this file proves what nothing else can:

1. the migration DDL is valid and the writer's SQL binds against it;
2. ``is_open`` is GENERATED from the two column groups and nothing can write it;
3. the ``ON CONFLICT ... WHERE (at, row_id) <= EXCLUDED`` guard refuses an
   out-of-order redelivery IN SQL;
4. a redelivered row only fills a previously NULL ledger sequence on the log;
5. (OMN-21107) the relationship closure read back from the tables, links
   re-derived from the stored ``raw_row``, closes a superseded ruling and lists
   its correction when both arrive before their target, twice.

It SKIPS (never ERRORs) without a reachable database and provisions a throwaway
schema so concurrent runs never collide. Signal: ``INTEGRATION_POSTGRES``.
"""

from __future__ import annotations

import os
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus
from uuid import uuid4

import asyncpg
import pytest

from omnimarket.events.enum_ledger_row_type import (
    EnumLedgerRowType,
)
from omnimarket.nodes.node_projection_work_ledger.handlers import (
    handler_work_ledger_projection as writer_module,
)
from omnimarket.nodes.node_projection_work_ledger.handlers.handler_work_ledger_projection import (
    WorkLedgerProjectionWriter,
)
from omnimarket.nodes.node_projection_work_ledger.handlers.handler_work_ledger_write_guard import (
    LedgerTestWriteRefusedError,
)
from omnimarket.projection.runner import MessageMeta

pytestmark = pytest.mark.integration

# A non-loopback host like the .201 runtime's DSN (host postgres). The test double
# never connects through it; the guard only reads it.
REAL_HOST_DSN = "postgresql://role_runtime@postgres:5432/omninode"

MIGRATION = (
    Path(__file__).resolve().parents[1]
    / "src/omnimarket/nodes/node_projection_work_ledger/migrations"
    / "0000_create_work_ledger.sql"
)
CLAIM = "2026-09-28T10:00:00Z | CLAIM | lane=alpha | ticket=OMN-1 | est ~1 lane-hours; displaces x; (OMN-1) | work"
TERMINAL = (
    "2026-09-28T10:30:00Z | TERMINAL | lane=alpha | ticket=OMN-1 | friction=none | done"
)
CLAIM_LATER = "2026-09-28T11:00:00Z | CLAIM | lane=alpha | ticket=OMN-2 | est ~1 lane-hours; displaces x; (OMN-2) | again"
HOLD = "2026-09-28T10:10:00Z | HOLD | lane=beta | id=2026-09-28T10:10:00Z-beta | surface=lab-dev | until=2026-09-28T12:00:00Z | reserved"


def _dsn() -> str:
    password = os.environ.get(
        "INTEGRATION_POSTGRES_PASSWORD", os.environ.get("POSTGRES_PASSWORD", "")
    )
    host = os.environ.get("INTEGRATION_POSTGRES_HOST", "localhost")
    port = os.environ.get("INTEGRATION_POSTGRES_PORT", "5432")
    user = os.environ.get("INTEGRATION_POSTGRES_USER", "postgres")
    db = os.environ.get("INTEGRATION_POSTGRES_DB", "omnibase_infra")
    return f"postgresql://{quote_plus(user)}:{quote_plus(password)}@{host}:{port}/{db}"


async def _connect_or_skip() -> asyncpg.Connection:
    if not os.environ.get(
        "INTEGRATION_POSTGRES_PASSWORD", os.environ.get("POSTGRES_PASSWORD", "")
    ):
        pytest.skip(
            "no Postgres password set -- skipping the OMN-19513 write-path gate"
        )
    try:
        return await asyncpg.connect(_dsn())
    except (OSError, asyncpg.PostgresError) as exc:  # pragma: no cover - infra
        pytest.skip(f"no reachable Postgres for the OMN-19513 write-path gate: {exc}")
    raise AssertionError("unreachable")


class _SingleConnectionAcquire:
    def __init__(self, connection: asyncpg.Connection) -> None:
        self._connection = connection

    async def __aenter__(self) -> asyncpg.Connection:
        return self._connection

    async def __aexit__(self, *exc: object) -> None:
        return None


class _SingleConnectionPool:
    def __init__(self, connection: asyncpg.Connection) -> None:
        self._connection = connection

    def acquire(self) -> _SingleConnectionAcquire:
        return _SingleConnectionAcquire(self._connection)


class _ConnectionDb:
    def __init__(self, connection: asyncpg.Connection, dsn: str = "") -> None:
        self._connection = connection
        self.dsn = dsn

    @property
    def pool(self) -> _SingleConnectionPool:
        return _SingleConnectionPool(self._connection)

    async def execute(self, sql: str, *args: Any) -> None:
        await self._connection.execute(sql, *args)

    async def connect(self) -> None: ...

    async def close(self) -> None: ...


@asynccontextmanager
async def _migrated(
    dsn: str = "",
) -> AsyncIterator[tuple[WorkLedgerProjectionWriter, asyncpg.Connection, str]]:
    connection = await _connect_or_skip()
    schema = f"omn19513_{uuid4().hex[:12]}"
    names = (
        "_INSERT_ROW",
        "_OPEN_ENTITY",
        "_CLOSE_ENTITY",
        "_SEQ_HOLDER",
        "_INSERT_SEQ_CONFLICT",
        "_UPSERT_LATEST",
        "_HELD_SEQ",
        "_NEXT_SEQ",
        "_HOLDER_IS_PROVISIONAL",
        "_MOVE_PROVISIONAL",
    )
    originals = {n: getattr(writer_module, n) for n in names}
    try:
        await connection.execute(f"CREATE SCHEMA {schema}")
        await connection.execute(
            MIGRATION.read_text().replace("omninode_internal.", f"{schema}.")
        )
        await connection.execute(
            (MIGRATION.parent / "0003_work_ledger_seq.sql")
            .read_text()
            .replace("omninode_internal.", f"{schema}.")
        )
        # 0010 grants the runtime role, which the throwaway schema lacks, so only 0009 is applied.
        await connection.execute(
            (MIGRATION.parent / "0009_work_ledger_seq_unique.sql")
            .read_text()
            .replace("omninode_internal.", f"{schema}.")
        )
        # OMN-24634: the provisional-sequence flag the writer's insert and move statements name.
        await connection.execute(
            (MIGRATION.parent / "0013_work_ledger_seq_provisional.sql")
            .read_text()
            .replace("omninode_internal.", f"{schema}.")
        )
        # OMN-23694: the newest-row-per-subject table; its grant (0012) names the runtime role, so only 0011 is applied.
        await connection.execute(
            (MIGRATION.parent / "0011_work_ledger_latest.sql")
            .read_text()
            .replace("omninode_internal.", f"{schema}.")
        )
        writer = WorkLedgerProjectionWriter()
        writer._db = _ConnectionDb(connection, dsn)  # type: ignore[assignment]
        for name, sql in originals.items():
            setattr(
                writer_module, name, sql.replace("omninode_internal.", f"{schema}.")
            )
        yield writer, connection, schema
    finally:
        for name, sql in originals.items():
            setattr(writer_module, name, sql)
        await connection.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
        await connection.close()


def _meta(topic: str) -> MessageMeta:
    return MessageMeta(partition=0, offset=1, fallback_id="omn19513", topic=topic)


async def _project(
    writer: WorkLedgerProjectionWriter, row_type: EnumLedgerRowType, raw: str
) -> None:
    await writer.project_event(row_type.topic, {"raw_row": raw}, _meta(row_type.topic))


@pytest.mark.integration
@pytest.mark.asyncio
async def test_the_ddl_is_valid_and_a_claim_lifecycle_binds_and_closes() -> None:
    async with _migrated() as (writer, connection, schema):
        await _project(writer, EnumLedgerRowType.CLAIM, CLAIM)
        row = await connection.fetchrow(f"SELECT * FROM {schema}.work_ledger_state")
        assert row is not None
        assert row["entity_key"] == "claim:alpha"
        assert row["is_open"] is True
        await _project(writer, EnumLedgerRowType.TERMINAL, TERMINAL)
        row = await connection.fetchrow(
            f"SELECT is_open FROM {schema}.work_ledger_state"
        )
        assert row is not None
        assert row["is_open"] is False
        await _project(writer, EnumLedgerRowType.CLAIM, CLAIM_LATER)
        row = await connection.fetchrow(
            f"SELECT is_open, ticket FROM {schema}.work_ledger_state"
        )
        assert row is not None
        assert row["is_open"] is True
        assert row["ticket"] == "OMN-2"


@pytest.mark.integration
@pytest.mark.asyncio
async def test_an_older_opening_row_cannot_overwrite_a_newer_one_in_sql() -> None:
    async with _migrated() as (writer, connection, schema):
        await _project(writer, EnumLedgerRowType.CLAIM, CLAIM_LATER)
        await _project(writer, EnumLedgerRowType.CLAIM, CLAIM)
        row = await connection.fetchrow(
            f"SELECT ticket FROM {schema}.work_ledger_state"
        )
        assert row is not None
        assert row["ticket"] == "OMN-2"


@pytest.mark.integration
@pytest.mark.asyncio
async def test_a_redelivered_row_is_one_log_row() -> None:
    async with _migrated() as (writer, connection, schema):
        await _project(writer, EnumLedgerRowType.HOLD, HOLD)
        await _project(writer, EnumLedgerRowType.HOLD, HOLD)
        assert (
            await connection.fetchval(f"SELECT count(*) FROM {schema}.work_ledger_rows")
            == 1
        )
        assert (
            await connection.fetchval(
                f"SELECT count(*) FROM {schema}.work_ledger_state"
            )
            == 1
        )


@pytest.mark.integration
@pytest.mark.asyncio
async def test_is_open_is_generated_and_cannot_be_written() -> None:
    async with _migrated() as (writer, connection, schema):
        await _project(writer, EnumLedgerRowType.CLAIM, CLAIM)
        with pytest.raises(asyncpg.PostgresError):
            await connection.execute(
                f"UPDATE {schema}.work_ledger_state SET is_open = false"
            )


@pytest.mark.integration
@pytest.mark.asyncio
async def test_the_runtime_shape_writes_with_pytest_imported_and_no_test_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OMN-17427: the runtime imports pytest but sets no test env; its write must land, not stop the process."""
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.delenv("ONEX_TEST_CONTEXT", raising=False)
    assert "pytest" in sys.modules
    async with _migrated(REAL_HOST_DSN) as (writer, connection, schema):
        await _project(writer, EnumLedgerRowType.CLAIM, CLAIM)
        count = await connection.fetchval(
            f"SELECT count(*) FROM {schema}.work_ledger_rows"
        )
        assert count == 1


@pytest.mark.integration
@pytest.mark.asyncio
async def test_a_test_context_write_to_a_real_host_is_refused_without_system_exit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OMN-19513 still holds: under a test signal a real-host DSN writes nothing, and the refusal is an ordinary error."""
    monkeypatch.setenv("ONEX_TEST_CONTEXT", "1")
    async with _migrated(REAL_HOST_DSN) as (writer, connection, schema):
        with pytest.raises(LedgerTestWriteRefusedError):
            await _project(writer, EnumLedgerRowType.CLAIM, CLAIM)
        count = await connection.fetchval(
            f"SELECT count(*) FROM {schema}.work_ledger_rows"
        )
        assert count == 0


@pytest.mark.asyncio
async def test_ledger_seq_replay_fills_null_and_never_overwrites() -> None:
    async with _migrated() as (writer, connection, schema):
        topic = EnumLedgerRowType.CLAIM.topic
        for ledger_seq, expected in ((None, None), (7, 7), (99, 7), (None, 7)):
            await writer.project_event(
                topic, {"raw_row": CLAIM, "ledger_seq": ledger_seq}, _meta(topic)
            )
            stored = await connection.fetchval(
                f"SELECT ledger_seq FROM {schema}.work_ledger_rows"
            )
            assert stored == expected
        assert (
            await connection.fetchval(f"SELECT count(*) FROM {schema}.work_ledger_rows")
            == 1
        )


@pytest.mark.integration
@pytest.mark.asyncio
async def test_accepted_row_topic_bootstrap_row_gains_its_sequence_from_the_live_twin() -> (
    None
):
    """OMN-25630: the accepted-row topic's bootstrap row and its sequenced live twin are one log row on a real table."""
    from omnimarket.events.model_ledger_row_event import work_ledger_row_id
    from omnimarket.models.model_work_ledger_accepted_row import (
        EnumAcceptedRowSource,
        ModelAcceptedRowEvent,
    )
    from omnimarket.nodes.node_projection_work_ledger.contract_topics import (
        TOPIC_ACCEPTED_ROW,
    )

    def event(source: EnumAcceptedRowSource, seq: int | None) -> dict[str, Any]:
        return ModelAcceptedRowEvent(
            ledger_id="rolling-work-ledger",
            row_id=work_ledger_row_id(CLAIM),
            raw_row=CLAIM,
            source=source,
            ledger_seq=seq,
            legacy_ordinal=1 if seq is None else None,
        ).model_dump(mode="json")

    async with _migrated() as (writer, connection, schema):
        for source, seq, expected in (
            (EnumAcceptedRowSource.BOOTSTRAP, None, None),
            (EnumAcceptedRowSource.BOOTSTRAP, None, None),  # a replayed bootstrap row
            (EnumAcceptedRowSource.LIVE, 7, 7),  # the live twin carries the sequence
            (EnumAcceptedRowSource.LIVE, 7, 7),  # its redelivery
        ):
            await writer.project_event(
                TOPIC_ACCEPTED_ROW, event(source, seq), _meta(TOPIC_ACCEPTED_ROW)
            )
            stored = await connection.fetchval(
                f"SELECT ledger_seq FROM {schema}.work_ledger_rows"
            )
            assert stored == expected
        assert (
            await connection.fetchval(f"SELECT count(*) FROM {schema}.work_ledger_rows")
            == 1
        )
        entity = await connection.fetchval(
            f"SELECT entity_key FROM {schema}.work_ledger_state"
        )
        assert entity == "claim:alpha"


@pytest.mark.asyncio
async def test_ledger_seq_window_presence_includes_rows_outside_window(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from datetime import UTC, datetime

    from omnimarket.handlers.work_ledger_seq_gap import PostgresWorkLedgerSeqReader
    from omnimarket.nodes.node_work_ledger_seq_gap_effect import (
        HandlerWorkLedgerSeqGap,
    )
    from omnimarket.nodes.node_work_ledger_seq_gap_effect.models import (
        ModelWorkLedgerSeqGapRequest,
    )

    async with _migrated() as (_writer, connection, schema):
        # Rows written before 0009 can still hold a duplicate seq; drop the index so the reader sees one.
        await connection.execute(f"DROP INDEX {schema}.uq_work_ledger_rows_seq")
        # The window spans seqs 2..5; seq 3 exists outside its timestamp bounds.
        # Seq 4 is missing, seq 5 is duplicated, and an unsequenced row is newest.
        for row_id, seq, timestamp in (
            ("a", 1, "2026-10-07T12:00:00+00:00"),
            ("b", 2, "2026-10-08T01:00:00+00:00"),
            ("c", 3, "2026-10-07T12:00:00+00:00"),
            ("d", 5, "2026-10-08T02:00:00+00:00"),
            ("e", 5, "2026-10-07T12:00:00+00:00"),
            ("f", None, "2026-10-08T03:00:00+00:00"),
            ("g", 100, "2026-10-08T01:00:00+00:00"),
        ):
            await connection.execute(
                f"""INSERT INTO {schema}.work_ledger_rows
                    (row_id, ledger_id, row_ts, row_type, raw_row, projected_at, ledger_seq)
                    VALUES ($1, $2, $3, 'STATUS', $1, $3, $4)""",
                row_id,
                "other-ledger" if row_id == "g" else "rolling-work-ledger",
                datetime.fromisoformat(timestamp),
                seq,
            )
        monkeypatch.setenv("WORK_LEDGER_SEQ_INTEGRATION_DSN", _dsn())
        reader = PostgresWorkLedgerSeqReader(
            "WORK_LEDGER_SEQ_INTEGRATION_DSN", f"{schema}.work_ledger_rows"
        )
        report = HandlerWorkLedgerSeqGap(reader).handle(
            ModelWorkLedgerSeqGapRequest(
                correlation_id=uuid4(),
                since=datetime(2026, 10, 8, tzinfo=UTC),
                until=datetime(2026, 10, 8, 23, 59, 59, tzinfo=UTC),
            )
        )
        assert (report.from_seq, report.to_seq) == (2, 5)
        assert report.first_missing_seq == 4
        assert report.missing_count == 1
        assert report.contiguous_through == 3
        assert report.duplicate_seqs == (5,)
        assert report.duplicate_count == 1
        assert report.rows_with_seq == 4
        assert report.rows_without_seq == 1
        assert report.max_seq_row_ts == datetime(2026, 10, 8, 2, tzinfo=UTC)
        assert report.newest_row_ts == datetime(2026, 10, 8, 3, tzinfo=UTC)


def _claim_n(n: int) -> str:
    return f"2026-11-15T10:{n:02d}:00Z | CLAIM | lane=alpha{n} | ticket=OMN-{n} | est ~1 lane-hours; displaces x; (OMN-{n}) | work"


async def _live(writer: WorkLedgerProjectionWriter, n: int, seq: int | None) -> None:
    topic = EnumLedgerRowType.CLAIM.topic
    await writer.project_event(
        topic,
        {"raw_row": _claim_n(n), "ledger_seq": seq, "source": "onex-ledger"},
        _meta(topic),
    )


async def _seq_of(connection: asyncpg.Connection, schema: str, n: int) -> int | None:
    return await connection.fetchval(
        f"SELECT ledger_seq FROM {schema}.work_ledger_rows WHERE raw_row = $1",
        _claim_n(n),
    )


@pytest.mark.integration
@pytest.mark.asyncio
async def test_provisional_rows_keep_their_arrival_order_over_three_judge_rows() -> (
    None
):
    """Review of omnimarket#6306, finding 3, on the real unique index and the real move statement."""
    async with _migrated() as (writer, connection, schema):
        for n in (1, 2, 3):
            await _live(writer, n, n)  # the judge's rows 1-3
        await _live(writer, 7, None)  # provisional a: 4
        await _live(writer, 8, None)  # provisional b: 5
        for n in (4, 5, 6):
            await _live(writer, n, n)  # the judge's rows 4-6, each stating a number
            a, b = (
                await _seq_of(connection, schema, 7),
                await _seq_of(connection, schema, 8),
            )
            assert a is not None
            assert b is not None
            assert a < b, f"order lost after judge {n}: a={a} b={b}"
        judged = [await _seq_of(connection, schema, n) for n in (1, 2, 3, 4, 5, 6)]
        assert judged == [1, 2, 3, 4, 5, 6]
        conflicts = await connection.fetchval(
            f"SELECT count(*) FROM {schema}.work_ledger_seq_conflicts"
        )
        assert conflicts == 0
        assert writer.provisional_rows_moved >= 2


@pytest.mark.integration
@pytest.mark.asyncio
async def test_provisional_rows_moved_leaves_the_row_being_written_out_on_real_postgres() -> (
    None
):
    """Third review of omnimarket#6306, finding 4: provisional rows at 1 and 2, the judge accepts the second as 1."""
    async with _migrated() as (writer, connection, schema):
        await _live(writer, 7, None)  # provisional 1
        await _live(writer, 8, None)  # provisional 2
        await _live(writer, 8, 1)  # the judge accepts the second row as 1
        assert await _seq_of(connection, schema, 8) == 1
        assert await _seq_of(connection, schema, 7) == 3
        conflicts = await connection.fetchval(
            f"SELECT count(*) FROM {schema}.work_ledger_seq_conflicts"
        )
        assert conflicts == 0
        assert writer.provisional_rows_moved == 1  # one row moved, not two


@pytest.mark.integration
@pytest.mark.asyncio
async def test_provisional_row_is_unsequenced_to_the_gap_check_and_the_parity_split(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Review of omnimarket#6306, finding 2, on a real table: judge 1-3, judge 4 lost, a live row takes 4, judge 5."""
    from omnimarket.handlers.work_ledger_seq_gap import PostgresWorkLedgerSeqReader
    from omnimarket.nodes.node_projection_work_ledger.parity_unsequenced import (
        SELECT_UNSEQUENCED,
    )

    async with _migrated() as (writer, connection, schema):
        for n in (1, 2, 3):
            await _live(writer, n, n)
        await _live(writer, 7, None)  # takes 4, provisional
        assert await _seq_of(connection, schema, 7) == 4
        await _live(writer, 5, 5)  # judge 5 arrives, judge 4 never did
        monkeypatch.setenv("WORK_LEDGER_SEQ_INTEGRATION_DSN", _dsn())
        facts = PostgresWorkLedgerSeqReader(
            "WORK_LEDGER_SEQ_INTEGRATION_DSN", f"{schema}.work_ledger_rows"
        ).read_gap_facts(
            ledger_id="rolling-work-ledger", from_seq=1, since=None, until=None
        )
        assert facts.gaps == ((4, 4),)
        assert facts.rows_with_seq == 4
        assert facts.rows_without_seq == 1
        assert facts.max_seq == 5
        rows = await connection.fetch(
            SELECT_UNSEQUENCED.replace("omninode_internal.", f"{schema}."),
            datetime(2026, 11, 15, tzinfo=UTC),
            datetime(2026, 11, 16, tzinfo=UTC),
        )
        provisional_id = await connection.fetchval(
            f"SELECT row_id FROM {schema}.work_ledger_rows WHERE raw_row = $1",
            _claim_n(7),
        )
        assert [r["row_id"] for r in rows] == [provisional_id]


RULING = '2026-10-01T09:00:00Z | RULING | lane=orch | ticket=OMN-1 | kind=decision | "use the lab" | first answer'
SUPERSEDING = '2026-10-01T10:00:00Z | RULING | lane=orch | ticket=OMN-1 | kind=decision | supersedes=2026-10-01T09:00:00Z | "use the pool" | replaces it'
CORRECTION = "2026-10-01T09:10:00Z | CORRECTION | lane=orch | ticket=OMN-1 | corrects=2026-10-01T09:00:00Z | operator_span=0:11 | the quoted cell holds framing"


@pytest.mark.integration
@pytest.mark.asyncio
async def test_the_closure_read_back_from_the_tables_is_order_independent() -> None:
    from omnimarket.handlers.work_ledger_fold import (
        close_relationships,
        links_for_rows,
    )

    async with _migrated() as (writer, connection, schema):
        # The superseding and correcting rows arrive before their target, twice.
        for _ in range(2):
            await _project(writer, EnumLedgerRowType.RULING, SUPERSEDING)
            await _project(writer, EnumLedgerRowType.CORRECTION, CORRECTION)
        await _project(writer, EnumLedgerRowType.RULING, RULING)
        raw = [
            r["raw_row"]
            for r in await connection.fetch(
                f"SELECT raw_row FROM {schema}.work_ledger_rows "
                "WHERE row_type IN ('RULING', 'OPERATOR-CONSENT', 'CORRECTION')"
            )
        ]
        assert sorted(raw) == sorted([RULING, SUPERSEDING, CORRECTION])
        state = {
            r["entity_key"]: dict(r)
            for r in await connection.fetch(f"SELECT * FROM {schema}.work_ledger_state")
        }
        closure, unresolved = close_relationships(state, links_for_rows(raw))
        assert unresolved == ()
        ruling = closure["ruling:2026-10-01T09:00:00Z:orch"]
        assert ruling["is_open"] is False
        assert len(ruling["superseded_by"]) == 1
        assert len(ruling["corrected_by"]) == 1
        assert closure["ruling:2026-10-01T10:00:00Z:orch"]["is_open"] is True


LATEST_ROWS = (
    (EnumLedgerRowType.CLAIM, CLAIM),
    (
        EnumLedgerRowType.TERMINAL,
        TERMINAL.replace("friction=none |", "friction=none | outcome=done |"),
    ),
    (EnumLedgerRowType.CLAIM, CLAIM_LATER),
)


@pytest.mark.integration
@pytest.mark.asyncio
async def test_latest_keeps_the_newest_row_per_subject_and_type_in_any_order() -> None:
    """OMN-23694: the writer's upsert binds against the migration and keeps the newest row per key, in SQL."""
    async with _migrated() as (writer, connection, schema):
        for row_type, raw in reversed(LATEST_ROWS):
            await _project(writer, row_type, raw)
        rows = await connection.fetch(
            f"SELECT subject_kind, subject, row_type, ticket, outcome FROM {schema}.work_ledger_latest"
            " ORDER BY subject_kind, subject, row_type"
        )
        got = [tuple(r) for r in rows]
        assert ("lane", "alpha", "CLAIM", "OMN-2", None) in got
        assert ("lane", "alpha", "TERMINAL", "OMN-1", "done") in got
        assert ("ticket", "OMN-1", "CLAIM", "OMN-1", None) in got
        assert ("ticket", "OMN-1", "TERMINAL", "OMN-1", "done") in got
        assert ("ticket", "OMN-2", "CLAIM", "OMN-2", None) in got
        assert len(got) == 5


@pytest.mark.integration
@pytest.mark.asyncio
async def test_latest_backfill_of_the_migration_equals_the_writers_state() -> None:
    """The migration's backfill over rows already held gives the state the writer's upserts give (cells included)."""
    async with _migrated() as (writer, connection, schema):
        for row_type, raw in LATEST_ROWS:
            await _project(writer, row_type, raw)
        written = [
            tuple(r)
            for r in await connection.fetch(
                f"SELECT subject_kind, subject, row_type, row_id, at, lane, ticket, pr, outcome, to_cell"
                f" FROM {schema}.work_ledger_latest ORDER BY 1, 2, 3"
            )
        ]
        await connection.execute(f"DELETE FROM {schema}.work_ledger_latest")
        await connection.execute(
            (MIGRATION.parent / "0011_work_ledger_latest.sql")
            .read_text()
            .replace("omninode_internal.", f"{schema}.")
        )
        backfilled = [
            tuple(r)
            for r in await connection.fetch(
                f"SELECT subject_kind, subject, row_type, row_id, at, lane, ticket, pr, outcome, to_cell"
                f" FROM {schema}.work_ledger_latest ORDER BY 1, 2, 3"
            )
        ]
        assert written
        assert backfilled == written


@pytest.mark.integration
@pytest.mark.asyncio
async def test_the_serve_database_writer_sequences_rows_and_their_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OMN-19609: on the database the serve lands each request with the next ledger_seq and its state,
    through the projection's own persistence, and finds it again by its req= cell."""
    import asyncio
    from uuid import UUID

    from omnimarket.nodes.node_work_ledger_append_effect.adapters import database_flip
    from omnimarket.nodes.node_work_ledger_append_effect.adapters.database_flip import (
        PostgresLedgerStore,
        file_row_ids,
        projection_latest_row_types,
    )

    async with _migrated() as (_writer, connection, schema):
        await connection.execute(
            f"INSERT INTO {schema}.work_ledger_rows (row_id, ledger_id, row_ts, row_type, raw_row, "
            "source, projected_at, ledger_seq) VALUES ('seed', 'rolling-work-ledger', now(), 'STATUS', "
            "'seed', 'onex-ledger', now(), 41)"
        )
        store = PostgresLedgerStore(
            _dsn(),
            latest_row_types=projection_latest_row_types(),
            window_hours=24,
            schema=schema,
        )
        first = UUID("00000000-0000-4000-8000-0000000000a1")
        claim = f"{CLAIM} | req={first}"
        landed = await asyncio.to_thread(store.append, first, 1, claim + "\n")
        assert landed.ledger_seqs == (42,)
        state = await connection.fetchrow(
            f"SELECT entity_key, is_open FROM {schema}.work_ledger_state"
        )
        assert state is not None
        assert state["entity_key"] == "claim:alpha"
        assert state["is_open"] is True
        second = UUID("00000000-0000-4000-8000-0000000000a2")
        terminal = f"{TERMINAL} | req={second}\n{HOLD} | req={second}"
        again = await asyncio.to_thread(store.append, second, 2, terminal + "\n")
        assert again.ledger_seqs == (43, 44)
        held = await asyncio.to_thread(store.lookup, first)
        assert held is not None
        assert held.ledger_seqs == (42,)
        assert await asyncio.to_thread(store.lookup, UUID(int=7)) is None
        # OMN-28167: a request that landed after the first read is found too, and one with two rows gives both,
        # whatever the page the request ids are read in.
        monkeypatch.setattr(database_flip, "REQUEST_PAGE_ROWS", 1)
        paged = PostgresLedgerStore(
            _dsn(),
            latest_row_types=projection_latest_row_types(),
            window_hours=24,
            schema=schema,
        )
        both = await asyncio.to_thread(paged.lookup, second)
        assert both is not None
        assert both.ledger_seqs == (43, 44)
        third = UUID("00000000-0000-4000-8000-0000000000a3")
        assert await asyncio.to_thread(paged.lookup, third) is None
        await asyncio.to_thread(store.append, third, 1, f"{HOLD} | req={third}\n")
        late = await asyncio.to_thread(paged.lookup, third)
        assert late is not None
        assert late.ledger_seqs == (45,)
        assert await asyncio.to_thread(store.missing_row_ids, file_row_ids(claim)) == []
        source = await connection.fetchval(
            f"SELECT source FROM {schema}.work_ledger_rows WHERE ledger_seq = 42"
        )
        assert source == "work-ledger-serve"
