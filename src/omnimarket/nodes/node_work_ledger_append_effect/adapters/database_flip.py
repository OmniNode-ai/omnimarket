# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The serve's database-only write path, chosen in the settings store (OMN-19609, L13).

RULING 2026-12-05T21:56:28Z: writes go to the database only. Each command is judged by the reducer's
guards (the file judge's rules, ported with their names) on the database's own rows, and the accepted
rows are stored in ``work_ledger_rows`` with the next ``ledger_seq`` and their state, in one transaction
under the ledger's advisory lock, through the projection's own persistence. Nothing appends to the file.

THE SWITCH. ``append_mode`` of the ``work_ledger_serve_mode`` overlay, held in the settings store and
read from its host snapshot under ``ONEX_SKILL_OVERLAY_ROOTS``. The serve reads it at start and follows
it; a change to ``bus`` runs the fenced handover, a change back to ``file`` the rollback. No record keeps
the serve where it is: on the file before the handover, on the database after it, so a setting that goes
missing never starts a rollback.

THE HANDOVER. After the in-flight file appends drain, every row of the live file must be in the
database. The file judge's rows reach it through the emit journal, which on 2026-12-14 ran ten minutes
behind and had lost two rows to a restart, so the handover writes the rows that are still missing itself,
each under the sequence the file judge gave it: the judge's cache holds the last one and the rows count
back from it, and one row the database holds under another sequence refuses the handover. The journal's
late copy of such a row changes nothing. Once every
check has passed it makes the file read-only and writes the export watermark: from that write on the
database is the authority on this host, whatever this process does next.

A RESTART. A serve that starts and finds the watermark fences itself before it takes one command and
resumes on the database, without comparing the file (the export only lags behind it). While the database
does not answer, the fence holds and every command gets the retry receipt.

THE ROLLBACK. Set back to ``file``, the serve fences, drains, writes the rows the file lacks, gives the
file judge its sequence back, makes the file writable and removes the watermark; then the file judge is back.

CONFIGURATION, fail-fast: ``OMNINODE_INTERNAL_DB_URL``, or ``ONEX_WORK_LEDGER_DB_ENV_FILE`` naming a
KEY=VALUE file (read, never sourced) that holds it, or, on a ledger the database owns, the file the
handover recorded beside it. The DSN is never printed.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import importlib
import logging
import os
import re
import threading
import time
from collections.abc import Awaitable, Callable, Coroutine, Iterator, Mapping, Sequence
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Any, Protocol
from uuid import UUID

from omnimarket.handlers.ledger_row_grammar import (
    CANONICAL_TYPES,
    GOVERNED_LEDGER_NAMES,
)
from omnimarket.handlers.node_overlay_reader import (
    NodeOverlayNotFoundError,
    load_structured_overlay,
)
from omnimarket.handlers.work_ledger_fold import fold_row
from omnimarket.models.model_lane_open_claim import ModelLaneHistoryFact
from omnimarket.models.model_work_ledger_fold_request import ModelWorkLedgerFoldRequest
from omnimarket.models.overlay_documents.model_work_ledger_serve_mode_overlay import (
    ModelWorkLedgerServeModeOverlay,
)
from omnimarket.models.work_ledger_append import ModelBusAppend
from omnimarket.nodes.node_projection_work_ledger.handlers.handler_work_ledger_projection import (
    ADVISORY_LOCK,
    persist_folded_row,
)
from omnimarket.nodes.node_work_ledger_append_effect.adapters.append_stage_times import (
    count_connection,
    stage,
)
from omnimarket.nodes.node_work_ledger_append_effect.adapters.ledger_export import (
    LedgerExporter,
    PostgresExportRows,
    ProtocolExportRows,
    read_export_watermark,
    read_seq_cache,
    recorded_db_env_file,
)
from omnimarket.nodes.node_work_ledger_append_effect.adapters.request_index import (
    RequestIndex,
)
from omnimarket.nodes.node_work_ledger_append_effect.protocols.bus_ledger_store import (
    LedgerStoreConnectionLostError,
    LedgerStoreRecordError,
    LedgerStoreUnavailableError,
)
from omnimarket.nodes.node_work_ledger_reducer_compute.logic.work_ledger_judge import (
    JudgeHistory,
    judge_row,
)
from omnimarket.nodes.node_work_ledger_reducer_compute.logic.work_ledger_question_guard import (
    OpenQuestions,
)

logger = logging.getLogger(__name__)

SERVE_MODE_OVERLAY_ID = "work_ledger_serve_mode"
DB_URL_ENV = "OMNINODE_INTERNAL_DB_URL"
DB_ENV_FILE_ENV = "ONEX_WORK_LEDGER_DB_ENV_FILE"
LEDGER_ID = "rolling-work-ledger"
SOURCE = "work-ledger-serve"
# The one name the row guards govern; a serve with no ledger file judges its rows under it.
(LEDGER_NAME,) = GOVERNED_LEDGER_NAMES
FILE_JUDGE_SOURCE = "onex-ledger"
SCHEMA = "omninode_internal"
# How far back a redelivered request is looked up by its req= cell, in sequences: a writer retries within
# minutes, and the bound keeps the lookup on the sequence index (about a week of rows), never the row's stamp.
REQUEST_LOOKUP_ROWS = 100_000
REQUEST_PAGE_ROWS = 10_000
CONNECT_TIMEOUT_S = 10.0
COMMAND_TIMEOUT_S = 30.0
# The one check-then-append step of every serve of a ledger, whichever host it runs on (OMN-19609).
SERVE_LOCK = "work-ledger-serve"
# A serve that stops mid-step (its host loses power, its process hangs) holds that lock no longer than this: the
# server drops a peer that answers no keepalive, and ends a transaction left idle.
HELD_SESSION: tuple[tuple[str, str], ...] = (
    ("tcp_keepalives_idle", "5"),
    ("tcp_keepalives_interval", "5"),
    ("tcp_keepalives_count", "3"),
    ("idle_in_transaction_session_timeout", "'60s'"),
)
# SQLSTATE classes of a database that is not there for us now: connection, resources, shutdown, a lost race.
_UNAVAILABLE_SQLSTATE = ("08", "53", "57", "40")
# The server ended the session: shut down or terminated, or left idle in a transaction.
_SESSION_ENDED_SQLSTATE = ("57P01", "57P02", "57P05", "25P03")
# How long the loop runs after an unclassed fault on the held connection, to see whether the peer has closed it.
_DROP_SETTLE_S = 0.05

_ROW_START = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z \| ([^|\r\n]+?)\s*(?:\||$)"
)
# Payload row types whose guards read the ledger before them (ids, hold surfaces, the CLAIM a
# TERMINAL closes, ruling subjects, open questions, ruling citations, a correction's span).
_STATE_READING_TYPES = frozenset(
    {"RULING", "TERMINAL", "MSG", "ACK", "HOLD", "RELEASE", "CORRECTION"}
)


class WorkLedgerDbConfigError(RuntimeError):
    """The database is not configured for the serve."""


def load_serve_mode(
    environ: Mapping[str, str] | None = None,
) -> ModelWorkLedgerServeModeOverlay:
    """The write mode the settings store holds; no record is the file, as the serve was."""
    try:
        return load_structured_overlay(
            SERVE_MODE_OVERLAY_ID, ModelWorkLedgerServeModeOverlay, environ
        )
    except NodeOverlayNotFoundError:
        return ModelWorkLedgerServeModeOverlay()


def resolve_db_url(
    environ: Mapping[str, str] | None = None,
    *,
    ledger: Path | None = None,
    env_file_used: list[str] | None = None,
) -> str:
    env = os.environ if environ is None else environ
    direct = env.get(DB_URL_ENV, "").strip()
    if direct:
        return direct
    named = env.get(DB_ENV_FILE_ENV, "").strip()
    if not named and ledger is not None:
        named = recorded_db_env_file(ledger)
    if env_file_used is not None:
        env_file_used.append(named)
    if not named:
        raise WorkLedgerDbConfigError(
            f"neither {DB_URL_ENV} nor {DB_ENV_FILE_ENV} is set: the serve has no database (no default)"
        )
    for line in Path(named).read_text(encoding="utf-8").splitlines():
        key, sep, value = line.strip().partition("=")
        if sep and key.strip() == DB_URL_ENV and value.strip():
            return value.strip().strip("'\"")
    raise WorkLedgerDbConfigError(
        f"{DB_ENV_FILE_ENV} names a file with no {DB_URL_ENV}"
    )


async def _connect(dsn: str) -> Any:
    """The one place this module opens a database connection, from the DSN the caller resolved."""
    asyncpg = importlib.import_module(
        "asyncpg"
    )  # loaded at the boundary, not a module-level transport import
    return await asyncpg.connect(  # no-contract-check: DSN-injected boundary
        dsn, timeout=CONNECT_TIMEOUT_S, command_timeout=COMMAND_TIMEOUT_S
    )


def _is_unavailable(exc: Exception) -> bool:
    """True for a fault of the connection or the server, False for a fault of the statement or the rows."""
    if isinstance(exc, OSError | TimeoutError):
        return True
    state = getattr(exc, "sqlstate", None)
    if isinstance(state, str):
        return state[:2] in _UNAVAILABLE_SQLSTATE
    return (
        type(exc).__module__.startswith("asyncpg") and "Interface" in type(exc).__name__
    )


def _connection_lost(conn: Any, exc: BaseException | None) -> bool:
    """True when the fault took the connection with it, not one statement on it."""
    state = getattr(exc, "sqlstate", None)
    if isinstance(state, str) and (
        state.startswith("08") or state in _SESSION_ENDED_SQLSTATE
    ):
        return True
    if isinstance(exc, ConnectionError):
        return True
    is_closed = getattr(conn, "is_closed", None)
    return bool(is_closed is not None and is_closed())


def _run[T](coro: Coroutine[Any, Any, T]) -> T:
    """Run one database call; the serve calls the handler from a worker thread with no loop.

    A database that is not there raises :class:`LedgerStoreUnavailableError`, so the handler asks the
    writer to retry; any other fault keeps its own type."""
    with _unavailable_as_retry():
        return asyncio.run(coro)


@contextlib.contextmanager
def _unavailable_as_retry() -> Iterator[None]:
    try:
        yield
    except Exception as exc:
        if _is_unavailable(exc):
            raise LedgerStoreUnavailableError(type(exc).__name__) from exc
        raise


class _HeldStep:
    """A transaction that holds the ledger's serve lock; the rows land in it, so a lost holder lands none."""

    def __init__(self, loop: asyncio.AbstractEventLoop, conn: Any) -> None:
        self._loop = loop
        self.conn = conn
        self._tx = conn.transaction()
        self.open = False
        # The connection takes one caller at a time: the thread that holds the ledger.
        self.thread = threading.get_ident()

    def run[T](self, coro: Coroutine[Any, Any, T]) -> T:
        with _unavailable_as_retry():
            try:
                return self._loop.run_until_complete(coro)
            except Exception as exc:
                # A session ended between two statements can surface as the client's own protocol error,
                # which names no fault of the connection; the closed connection does.
                if _is_unavailable(exc) or not self._closed():
                    raise
                raise LedgerStoreUnavailableError(type(exc).__name__) from exc

    def _closed(self) -> bool:
        is_closed = getattr(self.conn, "is_closed", None)
        if is_closed is None:
            return False
        self._loop.run_until_complete(asyncio.sleep(_DROP_SETTLE_S))
        return bool(is_closed())

    async def begin(self, lock_key: str) -> None:
        await self._tx.start()
        self.open = True
        # The step's reads run in this transaction: each must see the rows committed before it, as a read on
        # its own connection did, whatever the database's default isolation is.
        await self.conn.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
        for name, value in HELD_SESSION:
            await self.conn.execute(f"SET LOCAL {name} = {value}")
        await self.conn.execute(ADVISORY_LOCK, lock_key)

    async def commit(self) -> None:
        self.open = False
        await self._tx.commit()

    async def rollback(self) -> None:
        """End a step that landed nothing."""
        self.open = False
        await self._tx.rollback()


def _blocks(rows: str) -> list[str]:
    blocks: list[list[str]] = []
    for line in rows.splitlines():
        if _ROW_START.match(line):
            blocks.append([line])
        elif blocks and line.strip():
            blocks[-1].append(line)
    return ["\n".join(block).strip() for block in blocks]


def _row_type(block: str) -> str:
    match = _ROW_START.match(block)
    return match.group(1).strip() if match else ""


def _has_request_cell(raw_row: str, request_id: UUID) -> bool:
    first = raw_row.splitlines()[0] if raw_row else ""
    return (
        re.search(rf" \| req={re.escape(str(request_id))}(?= \||$)", first) is not None
    )


class PostgresLedgerStore:
    """``work_ledger_rows`` as the ledger of record: the bus store port and the judge's history."""

    def __init__(
        self,
        dsn: str,
        *,
        latest_row_types: frozenset[str],
        window_hours: int,
        ledger_id: str = LEDGER_ID,
        source: str = SOURCE,
        schema: str = SCHEMA,
        connect: Callable[[str], Awaitable[Any]] | None = None,
    ) -> None:
        self._dsn = dsn
        self._connect = connect or _connect
        self._rows = f"{schema}.work_ledger_rows"
        self._latest_row_types = latest_row_types
        self._window_hours = window_hours
        self._ledger_id = ledger_id
        self._source = source
        self._held: _HeldStep | None = None
        self._step_loop: asyncio.AbstractEventLoop | None = None
        self._step_conn: Any = None
        self._requests = RequestIndex(REQUEST_LOOKUP_ROWS)
        self._requests_lock = threading.Lock()

    @contextlib.contextmanager
    def exclusive(self) -> Iterator[None]:
        """Hold this ledger's serve lock from the lookup of a request to the commit of its rows.

        Two hosts serve one ledger, each taking some writers' commands from the one consumer group, and a command
        can be on both for a moment when one of them is presumed dead. The lock is the database's own, on the
        connection that writes the rows: it goes with that connection, so a serve that lost it can write nothing.

        The connection stays open for the next step (OMN-28167): logging in for each command was 40% of the serve's
        time on a lab host. The transaction, and the lock with it, never outlives the step. A connection the server
        has dropped in between fails the step's first statement and is reported lost, so the step runs again on a
        new one."""
        kept = True
        try:
            with _unavailable_as_retry(), stage("connect"):
                loop, conn = self._step_connection()
            held = _HeldStep(loop, conn)
            with stage("lock"):
                held.run(held.begin(f"{SERVE_LOCK}:{self._ledger_id}"))
            self._held = held
            yield
            if held.open:
                held.run(held.rollback())
        except LedgerStoreUnavailableError as exc:
            kept = False
            conn = self._step_conn
            if conn is not None and _connection_lost(conn, exc.__cause__):
                raise LedgerStoreConnectionLostError(str(exc)) from exc
            raise
        except BaseException:
            kept = False
            raise
        finally:
            self._held = None
            if not kept:
                self._drop_step_connection()

    def _step_connection(self) -> tuple[asyncio.AbstractEventLoop, Any]:
        """The open connection of the last step, or a new one; the caller holds the append lock."""
        if self._step_loop is None:
            self._step_loop = asyncio.new_event_loop()
        if self._step_conn is not None and _connection_lost(self._step_conn, None):
            self._step_conn = None
        if self._step_conn is None:
            self._step_conn = self._step_loop.run_until_complete(self._open())
        return self._step_loop, self._step_conn

    def _drop_step_connection(self) -> None:
        """Close the step's connection: a transaction that landed nothing ends, and the lock goes."""
        loop, conn = self._step_loop, self._step_conn
        self._step_loop = self._step_conn = None
        if loop is None:
            return
        if conn is not None:
            with contextlib.suppress(Exception):
                loop.run_until_complete(conn.close(timeout=CONNECT_TIMEOUT_S))
        loop.close()

    async def _open(self) -> Any:
        count_connection()
        return await self._connect(self._dsn)

    def _held_here(self) -> _HeldStep | None:
        """The open held step, for the thread that holds it; no other caller may touch its connection."""
        held = self._held
        if held is None or not held.open or held.thread != threading.get_ident():
            return None
        return held

    def _read(self, name: str, sql: str, *args: object) -> list[Any]:
        """One read, timed as ``name``: on the held connection inside a step, else on its own."""
        held = self._held_here()
        if held is None:
            return _run(self._fetch(name, sql, *args))
        with stage(name):
            return list(held.run(held.conn.fetch(sql, *args)))

    async def _fetch(self, name: str, sql: str, *args: object) -> list[Any]:
        with stage("connect"):
            conn = await self._open()
        try:
            with stage(name):
                return list(await conn.fetch(sql, *args))
        finally:
            await conn.close()

    # --- the bus store port -------------------------------------------------------------------

    def lookup(self, request_id: UUID) -> ModelBusAppend | None:
        with self._requests_lock:
            self._read_new_requests()
            seqs = self._requests.sequences(str(request_id))
        if not seqs:
            return None
        records = self._read(
            "lookup",
            f"SELECT ledger_seq, raw_row FROM {self._rows} WHERE ledger_id = $1 "
            "AND ledger_seq = ANY($2::bigint[]) ORDER BY ledger_seq",
            self._ledger_id,
            seqs,
        )
        held = [r for r in records if _has_request_cell(r["raw_row"], request_id)]
        if len(held) != len(seqs):
            # A row this serve read was numbered again since: answer from the rows themselves.
            held = self._search_request(request_id)
        if not held:
            return None
        return ModelBusAppend(
            request_id=request_id,
            rows="".join(r["raw_row"] + "\n" for r in held),
            ledger_seqs=tuple(int(r["ledger_seq"]) for r in held),
        )

    def _read_new_requests(self) -> None:
        """Take in the request ids of the rows committed since the last read; the whole span the first time.

        In pages, each kept once read, so a slow database is asked for the rest and not for all of it again."""
        while True:
            head = self._requests.head
            after, bound = (
                (
                    f"(SELECT coalesce(max(ledger_seq), 0) FROM {self._rows} WHERE ledger_id = $1) - $2",
                    REQUEST_LOOKUP_ROWS,
                )
                if head is None
                else ("$2", head)
            )
            records = self._read(
                "lookup",
                "SELECT ledger_seq, ARRAY(SELECT cell[1] FROM regexp_matches("
                "split_part(raw_row, E'\\n', 1), ' \\| req=([0-9a-f-]{36})(?= \\||$)', 'g') AS cell) AS request_ids "
                f"FROM {self._rows} WHERE ledger_id = $1 AND ledger_seq > {after} ORDER BY ledger_seq LIMIT $3",
                self._ledger_id,
                bound,
                REQUEST_PAGE_ROWS,
            )
            self._requests.extend(
                (int(r["ledger_seq"]), r["request_ids"]) for r in records
            )
            if len(records) < REQUEST_PAGE_ROWS:
                return

    def _search_request(self, request_id: UUID) -> list[Any]:
        """The rows of the span that carry the request, searched by their text."""
        records = self._read(
            "lookup",
            f"SELECT ledger_seq, raw_row FROM {self._rows} WHERE ledger_id = $1 "
            f"AND ledger_seq > (SELECT coalesce(max(ledger_seq), 0) FROM {self._rows} "
            "WHERE ledger_id = $1) - $2 AND raw_row LIKE $3 ORDER BY ledger_seq",
            self._ledger_id,
            REQUEST_LOOKUP_ROWS,
            f"%req={request_id}%",
        )
        return [r for r in records if _has_request_cell(r["raw_row"], request_id)]

    def append(self, request_id: UUID, row_count: int, rows: str) -> ModelBusAppend:
        blocks = _blocks(rows)
        if len(blocks) != row_count or not blocks:
            raise ValueError(f"expected {row_count} rows, found {len(blocks)}")
        held = self._held_here()
        if held is not None:
            with stage("insert"):
                seqs = held.run(self._insert(held.conn, blocks))
            with stage("commit"):
                held.run(held.commit())
        else:
            seqs = _run(self._append(blocks))
        return ModelBusAppend(
            request_id=request_id,
            rows="".join(block + "\n" for block in blocks),
            ledger_seqs=tuple(seqs),
        )

    async def _append(self, blocks: list[str]) -> list[int]:
        with stage("connect"):
            conn = await self._open()
        try:
            with stage("insert"):
                async with conn.transaction():
                    return await self._insert(conn, blocks)
        finally:
            await conn.close()

    async def _insert(self, conn: Any, blocks: list[str]) -> list[int]:
        """Number and write the rows in the caller's transaction, under the ledger's write lock."""
        await conn.execute(ADVISORY_LOCK, f"work-ledger:{self._ledger_id}")
        head = await conn.fetchval(
            f"SELECT max(ledger_seq) FROM {self._rows} WHERE ledger_id = $1",
            self._ledger_id,
        )
        seq = int(head or 0)
        now = datetime.now(UTC)
        seqs: list[int] = []
        for block in blocks:
            seq += 1
            result = fold_row(
                ModelWorkLedgerFoldRequest(
                    raw_row=block,
                    ledger_id=self._ledger_id,
                    source=self._source,
                    ledger_seq=seq,
                )
            )
            written = await persist_folded_row(
                conn,
                result,
                latest_row_types=self._latest_row_types,
                now=now,
            )
            if written == 0:
                raise RuntimeError(
                    f"ledger_seq {seq} is already held: another writer appends to this ledger"
                )
            seqs.append(seq)
        return seqs

    def lane_history(self, lanes: Sequence[str]) -> tuple[ModelLaneHistoryFact, ...]:
        """Read whole CLAIM and TERMINAL rows with their stored ordering keys."""
        records = self._read(
            "history",
            f"SELECT raw_row AS text, ledger_seq, row_ts AS db_time FROM {self._rows} "
            "WHERE ledger_id = $1 AND row_type IN ('CLAIM', 'TERMINAL') "
            "AND row_lane = ANY($2::text[]) "
            "ORDER BY row_ts, ledger_seq NULLS FIRST",
            self._ledger_id,
            list(lanes),
        )
        try:
            return tuple(ModelLaneHistoryFact(**record) for record in records)
        except ValueError as exc:
            raise LedgerStoreRecordError from exc

    def holds_cell(self, cell: str) -> bool:
        """True when one of the last ``REQUEST_LOOKUP_ROWS`` rows carries ``cell`` as a whole pipe cell."""
        records = self._read(
            "lookup",
            f"SELECT raw_row FROM {self._rows} WHERE ledger_id = $1 "
            f"AND ledger_seq > (SELECT coalesce(max(ledger_seq), 0) FROM {self._rows} "
            "WHERE ledger_id = $1) - $2 AND strpos(raw_row, $3) > 0",
            self._ledger_id,
            REQUEST_LOOKUP_ROWS,
            f" | {cell}",
        )
        return any(
            f" | {cell} | " in f"{line} | "
            for r in records
            for line in r["raw_row"].splitlines()[:1]
        )

    def text(self) -> str:
        """The rows this serve accepted on the database, in sequence order."""
        records = self._read(
            "other",
            f"SELECT raw_row FROM {self._rows} WHERE ledger_id = $1 AND source = $2 "
            "AND ledger_seq IS NOT NULL ORDER BY ledger_seq",
            self._ledger_id,
            self._source,
        )
        return "".join(r["raw_row"] + "\n" for r in records)

    # --- the judge's history -------------------------------------------------------------------

    def window_text(self) -> str:
        return "".join(
            r["raw_row"] + "\n"
            for r in self._read(
                "window",
                f"SELECT raw_row FROM {self._rows} WHERE ledger_id = $1 "
                "AND row_ts > now() - make_interval(hours => $2) "
                "ORDER BY ledger_seq NULLS FIRST, row_ts",
                self._ledger_id,
                self._window_hours,
            )
        )

    def has_friction_row(self, lane: str) -> bool:
        records = self._read(
            "history",
            f"SELECT 1 FROM {self._rows} WHERE ledger_id = $1 AND row_type = 'FRICTION' "
            "AND row_lane = $2 LIMIT 1",
            self._ledger_id,
            lane,
        )
        return bool(records)

    def ruling_stamps(self) -> frozenset[str]:
        records = self._read(
            "history",
            f"SELECT DISTINCT left(raw_row, 20) AS stamp FROM {self._rows} "
            "WHERE ledger_id = $1 AND row_type = 'RULING'",
            self._ledger_id,
        )
        return frozenset(str(r["stamp"]) for r in records)

    def question_rows(self) -> str:
        """The operator questions, their answers and the ACKs that name an open one, oldest first."""
        records = self._read(
            "history",
            f"SELECT ledger_seq, row_ts, raw_row FROM {self._rows} WHERE ledger_id = $1 AND ("
            "row_type IN ('RULING', 'OPERATOR-CONSENT') "
            "OR (row_type = 'MSG' AND raw_row ILIKE '%operator%'))",
            self._ledger_id,
        )
        fold = OpenQuestions()
        ordered = sorted(records, key=lambda r: (r["row_ts"], r["ledger_seq"] or 0))
        fold.fold_text("".join(r["raw_row"].splitlines()[0] + "\n" for r in ordered))
        ids = [entry.question_id for entry in fold.open.values()]
        if ids:
            acks = self._read(
                "history",
                f"SELECT ledger_seq, row_ts, raw_row FROM {self._rows} WHERE ledger_id = $1 "
                "AND row_type = 'ACK' AND raw_row LIKE ANY($2::text[])",
                self._ledger_id,
                [f"%re={question_id}%" for question_id in ids],
            )
            ordered = sorted(
                [*records, *acks], key=lambda r: (r["row_ts"], r["ledger_seq"] or 0)
            )
        return "".join(r["raw_row"].splitlines()[0] + "\n" for r in ordered)

    # --- the handover ----------------------------------------------------------------------------

    def head(self) -> int:
        records = self._read(
            "other",
            f"SELECT coalesce(max(ledger_seq), 0) AS head FROM {self._rows} WHERE ledger_id = $1",
            self._ledger_id,
        )
        return int(records[0]["head"])

    def committed_head(self) -> int:
        return self.head()

    def row_id_at(self, seq: int) -> str | None:
        records = self._read(
            "other",
            f"SELECT row_id FROM {self._rows} WHERE ledger_id = $1 AND ledger_seq = $2",
            self._ledger_id,
            seq,
        )
        return str(records[0]["row_id"]) if records else None

    def sequences(self, row_ids: list[str]) -> dict[str, int | None]:
        """The judge's sequence of each held row; None for one the projection numbered, or that has none."""
        records = self._read(
            "other",
            f"SELECT row_id, ledger_seq, ledger_seq_provisional FROM {self._rows} "
            "WHERE row_id = ANY($1::text[])",
            row_ids,
        )
        return {
            str(r["row_id"]): None
            if r["ledger_seq"] is None or r["ledger_seq_provisional"]
            else int(r["ledger_seq"])
            for r in records
        }

    def place(self, rows: list[tuple[int | None, str]]) -> None:
        """Write file rows under the sequences the file judge gave them, all or none."""
        _run(self._place(rows))

    async def _place(self, rows: list[tuple[int | None, str]]) -> None:
        conn = await self._connect(self._dsn)
        try:
            async with conn.transaction():
                await conn.execute(ADVISORY_LOCK, f"work-ledger:{self._ledger_id}")
                now = datetime.now(UTC)
                for seq, block in rows:
                    result = fold_row(
                        ModelWorkLedgerFoldRequest(
                            raw_row=block,
                            ledger_id=self._ledger_id,
                            source=FILE_JUDGE_SOURCE,
                            ledger_seq=seq,
                        )
                    )
                    if not await persist_folded_row(
                        conn,
                        result,
                        latest_row_types=self._latest_row_types,
                        now=now,
                        stats={"moved": 0},
                    ):
                        raise SequenceMismatchError(
                            f"ledger_seq {seq} is held by another row than the file's"
                        )
        finally:
            await conn.close()

    def missing_row_ids(self, row_ids: list[str]) -> list[str]:
        if not row_ids:
            return []
        records = self._read(
            "other",
            f"SELECT row_id FROM {self._rows} WHERE row_id = ANY($1::text[])",
            row_ids,
        )
        held = {str(r["row_id"]) for r in records}
        return [row_id for row_id in row_ids if row_id not in held]


class SequenceMismatchError(RuntimeError):
    """The database numbers a row of the file otherwise than the file judge did."""


class ProtocolFileRowTable(Protocol):
    """What the handover needs of the database to bring in the file's last rows."""

    def sequences(self, row_ids: list[str]) -> dict[str, int | None]: ...

    def place(self, rows: list[tuple[int | None, str]]) -> None: ...

    def missing_row_ids(self, row_ids: list[str]) -> list[str]: ...


def place_missing_rows(store: ProtocolFileRowTable, ledger: Path, text: str) -> int:
    """Write the file's rows the database lacks, under the file judge's own sequences; how many.

    The file is drained: its last canonical row has the sequence the judge's cache holds, and the ones
    before it count down from there. A held row must carry exactly that sequence, or one from before this
    file began (the same text written twice, which the database holds once). 0 when the judge numbers
    nothing, or when the cache is not the cache of this text."""
    cache = read_seq_cache(ledger)
    if cache is None or cache[1] != len(text.encode("utf-8")):
        return 0
    rows: dict[str, tuple[str, list[int]]] = {}
    seq = cache[0]
    for block in reversed(_blocks(text)):
        row_id = hashlib.sha256(block.encode("utf-8")).hexdigest()
        seqs = rows.setdefault(row_id, (block, []))[1]
        if _row_type(block) in CANONICAL_TYPES:
            seqs.append(seq)
            seq -= 1
    held = store.sequences(list(rows))
    for row_id, (_, seqs) in rows.items():
        have = held.get(row_id)
        if have is not None and have > seq and have not in seqs:
            raise SequenceMismatchError(
                f"row {row_id[:12]} has ledger_seq {have} in the database and {seqs} in the file"
            )
    fresh = [
        (min(seqs) if seqs else None, block)
        for row_id, (block, seqs) in reversed(rows.items())
        if row_id not in held
    ]
    if fresh:
        store.place(fresh)
    return len(fresh)


class ProtocolJudgeWindow(JudgeHistory, Protocol):
    """The judge's history with the trailing window of rows the state guards read."""

    def window_text(self) -> str: ...


class ReducerBusJudge:
    """The file judge's guards, run by the reducer's judge on the database's rows."""

    def __init__(self, history: ProtocolJudgeWindow, *, ledger_name: str) -> None:
        self._history = history
        self._ledger_name = ledger_name

    def refusal(self, rows: str) -> str | None:
        reads_state = any(
            _row_type(block) in _STATE_READING_TYPES for block in _blocks(rows)
        )
        existing = self._history.window_text() if reads_state else ""
        verdict = judge_row(rows, existing, self._ledger_name, history=self._history)
        return verdict.reason


def file_row_ids(text: str) -> list[str]:
    """The row id (sha256 of the trimmed row, continuations included) of each row of a ledger text."""
    return [
        hashlib.sha256(block.encode("utf-8")).hexdigest()
        for block in _blocks(text)
        if _row_type(block)
    ]


def handover_check(
    store: PostgresLedgerStore,
    *,
    wait_seconds: float,
    sleep: Callable[[float], None] = time.sleep,
    ledger: Path | None = None,
) -> Callable[[str | None], str | None]:
    """The flip's check: every row of the drained file is in the database before it takes over.

    With ``ledger`` the rows still on their way are written first (:func:`place_missing_rows`)."""

    def check(text: str | None) -> str | None:
        if text is None:
            return None
        if ledger is not None:
            try:
                placed = place_missing_rows(store, ledger, text)
            except (
                SequenceMismatchError,
                LedgerStoreUnavailableError,
                ValueError,
            ) as exc:
                return f"the file's last rows were not written to the database: {exc}"
            logger.info("work-ledger handover: wrote %d rows of the file", placed)
        ids = file_row_ids(text)
        deadline = time.monotonic() + wait_seconds
        missing = store.missing_row_ids(ids)
        while missing and time.monotonic() < deadline:
            sleep(2.0)
            missing = store.missing_row_ids(missing)
        if missing:
            return (
                f"{len(missing)} of {len(ids)} rows of the file are not in the database "
                f"after {wait_seconds:g}s (first row_id {missing[0]}); backfill them, then flip again"
            )
        return None

    return check


def projection_latest_row_types(contract_path: Path | None = None) -> frozenset[str]:
    """The latest-state row types the projection contract declares, which the database writer keeps too."""
    import yaml

    # The contract file is read as data: the projection node's model is not imported across nodes.
    path = contract_path or (
        Path(__file__).resolve().parents[2]
        / "node_projection_work_ledger"
        / "contract.yaml"
    )
    with path.open(encoding="utf-8") as handle:
        contract = yaml.safe_load(handle)
    return frozenset(
        str(row_type) for row_type in contract["work_ledger"]["latest_row_types"]
    )


class ServeModeFollower:
    """Follows the settings store's write mode and moves the serve between the file and the database."""

    def __init__(
        self,
        handler: Any,
        *,
        ledger_name: str,
        ledger: Path | None = None,
        poll_seconds: float = 15.0,
        resume_poll_seconds: float = 2.0,
        drain_timeout_s: float = 30.0,
        handover_wait_s: float = 240.0,
        environ: Mapping[str, str] | None = None,
        export_rows: ProtocolExportRows | None = None,
        database_only: bool = False,
    ) -> None:
        """``database_only`` is a serve with no ledger file: it starts on the database and has nowhere else to go."""
        self._database_only = database_only
        self._handler = handler
        self._ledger_name = ledger_name
        self._ledger = ledger
        self._poll_seconds = poll_seconds
        self._resume_poll_seconds = resume_poll_seconds
        self._drain_timeout_s = drain_timeout_s
        self._handover_wait_s = handover_wait_s
        self._environ = environ
        self._export_rows = export_rows
        self._store: PostgresLedgerStore | None = None
        self._task: asyncio.Task[None] | None = None
        self._resuming = False
        self._last = ""

    def _bind(self, window_hours: int) -> PostgresLedgerStore:
        from omnimarket.nodes.node_work_ledger_append_effect.adapters.row_event_journal import (
            JournalAcceptedSink,
        )

        if self._store is None:
            store = PostgresLedgerStore(
                resolve_db_url(self._environ, ledger=self._ledger),
                latest_row_types=projection_latest_row_types(),
                window_hours=window_hours,
            )
            sink = JournalAcceptedSink.from_environment(self._environ)
            self._handler.bind_bus(
                store, ReducerBusJudge(store, ledger_name=self._ledger_name), sink
            )
            self._store = store
        return self._store

    def _env_file_named(self) -> str:
        """The env file the database address was read from, as the resolver reports it; '' when none."""
        used: list[str] = []
        # bound already; a fault here only leaves the record empty
        with contextlib.suppress(Exception):
            resolve_db_url(self._environ, ledger=self._ledger, env_file_used=used)
        return used[0] if used else ""

    def _exporter(self) -> LedgerExporter:
        if self._ledger is None:
            raise WorkLedgerDbConfigError("the serve follows no ledger file")
        rows = self._export_rows or PostgresExportRows(
            resolve_db_url(self._environ, ledger=self._ledger), connect=_connect
        )
        return LedgerExporter(rows, self._ledger)

    def hold_if_exported(self) -> bool:
        """Fence the serve when the database already owns its ledger; called before it takes a command."""
        if not self._database_only and (
            self._ledger is None or read_export_watermark(self._ledger) is None
        ):
            return False
        self._handler.hold_for_bus()
        self._resuming = True
        return True

    def _resume(self, window_hours: int) -> str:
        """Bind the database and lift the start's fence; on a fault the fence stays and the loop asks again."""
        try:
            self._bind(window_hours)
            self._handler.resume_on_bus()
        except Exception as exc:
            return (
                "the ledger is in the database and it is not bound "
                f"({type(exc).__name__}: {exc}); every command is asked to retry"
            )
        self._resuming = False
        return "resumed on the database"

    def apply_once(self) -> str:
        """Read the setting and move the serve if it says so; returns what it did, for the log."""
        from omnimarket.models.work_ledger_append import EnumLedgerAppendMode

        try:
            wanted = load_serve_mode(self._environ)
        except Exception as exc:  # a broken record keeps the serve where it stands
            if self._resuming:
                return self._resume(
                    ModelWorkLedgerServeModeOverlay().judge_window_hours
                )
            return f"serve mode unreadable ({type(exc).__name__}); staying {self._handler.mode}"
        if self._resuming:
            # A rollback starts from the database too: it has to write the rows the file lacks.
            return self._resume(wanted.judge_window_hours)
        if self._database_only:
            return ""
        current = self._handler.mode
        if (
            wanted.append_mode is EnumLedgerAppendMode.BUS
            and current is EnumLedgerAppendMode.FILE
        ):
            try:
                store = self._bind(wanted.judge_window_hours)
                exporter = self._exporter()
            except Exception as exc:
                return f"database not bound ({type(exc).__name__}: {exc}); staying on the file"
            flip = self._handler.flip_to_bus(
                self._drain_timeout_s,
                handover_check=handover_check(
                    store, wait_seconds=self._handover_wait_s, ledger=self._ledger
                ),
                commit=partial(exporter.take_over, db_env_file=self._env_file_named()),
            )
            return (
                f"flip to database: flipped={flip.flipped} mode={flip.mode} "
                f"fence_seq={flip.fence_seq} {flip.reason}"
            )
        if (
            wanted.append_mode is EnumLedgerAppendMode.FILE
            and current is EnumLedgerAppendMode.BUS
            and "append_mode" in wanted.model_fields_set  # said, not a default
        ):
            back = self._handler.rollback_to_file(
                self._drain_timeout_s, restore=self._exporter().hand_back
            )
            return f"rollback to file: restored={back.restored} mode={back.mode} {back.reason}"
        return ""

    def _step(self) -> str:
        """One pass that never ends the loop: a fault is the line it logs."""
        try:
            return self.apply_once()
        except Exception as exc:
            logger.exception("work-ledger serve mode: the pass failed")
            return (
                f"the pass failed ({type(exc).__name__}); staying {self._handler.mode}"
            )

    async def _loop(self) -> None:
        while True:
            done = await asyncio.to_thread(self._step)
            if done and (done != self._last or not self._resuming):
                logger.info("work-ledger serve mode: %s", done)
            self._last = done
            await asyncio.sleep(
                self._resume_poll_seconds if self._resuming else self._poll_seconds
            )

    def start(self) -> None:
        """Fence a ledger the database owns, then follow the setting; call it before the serve subscribes."""
        if self.hold_if_exported():
            logger.info(
                "work-ledger serve mode: the ledger is in the database; resuming there"
            )
        self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task


__all__: list[str] = [
    "DB_ENV_FILE_ENV",
    "DB_URL_ENV",
    "LEDGER_NAME",
    "SERVE_MODE_OVERLAY_ID",
    "PostgresLedgerStore",
    "ReducerBusJudge",
    "SequenceMismatchError",
    "ServeModeFollower",
    "WorkLedgerDbConfigError",
    "file_row_ids",
    "handover_check",
    "load_serve_mode",
    "place_missing_rows",
    "projection_latest_row_types",
    "resolve_db_url",
]
