# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Work-ledger projection: the pure fold and its effect-class writer (OMN-19513).

Rule 7a, two classes. ``HandlerProjectionWorkLedger`` is the definition-B fold
(typed in, typed out, no clock, no broker, no database).
``WorkLedgerProjectionWriter`` is the entry the runtime actually calls: it takes
the injected database handle, calls the fold and persists its result. It holds
no business logic of its own, and it declares in-process dispatch. Get either
half wrong and the symptom is identical: offsets commit, the table has zero rows
and nothing raises.

Ordering is enforced in SQL. Each state write touches only its own column group
under an ``ON CONFLICT ... WHERE (at, row_id) <= EXCLUDED`` guard, so a
redelivered or reordered event cannot move an entity backwards.
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
from collections.abc import Coroutine
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypeVar

if TYPE_CHECKING:
    import asyncpg

import yaml
from omnibase_core.enums.enum_question_status import EnumQuestionStatus
from omnibase_core.models.events.work.model_work_ledger_line import (
    dump_work_ledger_line,
    parse_work_ledger_line,
)
from omnibase_core.models.events.work.model_work_ledger_render import ROW_TYPE_BY_KIND

from omnimarket.enums.enum_work_ledger_entity_kind import (
    EnumWorkLedgerStateOp,
)
from omnimarket.events.enum_ledger_row_type import EnumLedgerRowType
from omnimarket.events.model_ledger_row_event import (
    work_ledger_event_id,
    work_ledger_row_id,
)
from omnimarket.handlers.work_ledger_fold import (
    WorkLedgerFoldError,
    fold_records,
    fold_row,
    rows_for_records,
)
from omnimarket.handlers.work_ledger_latest_fold import latest_entries_for_row
from omnimarket.models.model_projection_request import ModelProjectionRequest
from omnimarket.models.model_work_ledger_accepted_row import (
    EnumAcceptedRowSource,
    ModelAcceptedRowEvent,
)
from omnimarket.models.model_work_ledger_fold_request import (
    ModelWorkLedgerFoldRequest,
)
from omnimarket.models.model_work_ledger_fold_result import (
    ModelWorkLedgerFoldResult,
    ModelWorkLedgerStateOp,
)
from omnimarket.models.work_ledger_query.model_work_ledger_latest import (
    ModelWorkLedgerLatestEntry,
)
from omnimarket.nodes.node_projection_work_ledger.contract_topics import (
    ALL_SUBSCRIBE_TOPICS,
    SUBSCRIBE_TOPICS,
    TOPIC_ACCEPTED_ROW,
    TYPED_SUBSCRIBE_TOPICS,
)
from omnimarket.nodes.node_projection_work_ledger.handlers.handler_work_ledger_write_guard import (
    HandlerWorkLedgerWriteGuard,
)
from omnimarket.nodes.node_projection_work_ledger.models.model_work_ledger_projection import (
    ModelWorkLedgerProjectionConfig,
    ModelWorkLedgerProjectionInbound,
    ModelWorkLedgerProjectionRequest,
    ModelWorkLedgerProjectionResult,
)
from omnimarket.projection.envelope import strip_runner_injected_keys
from omnimarket.projection.error_classification import PoisonEventError
from omnimarket.projection.runner import (
    BaseProjectionRunner,
    MessageMeta,
)

logger = logging.getLogger(__name__)

ROWS_TABLE = "omninode_internal.work_ledger_rows"
STATE_TABLE = "omninode_internal.work_ledger_state"
CONFLICTS_TABLE = "omninode_internal.work_ledger_seq_conflicts"
SEQ_CONFLICT_REASON = "ledger_seq already held by another row"

# A row first projected by an older emitter or the emit backfill gains its seq when the sequenced event
# arrives. A stored judge sequence is immutable, never overwritten. A projection-assigned (provisional)
# sequence is the one exception: the judge's own number for the same row replaces it (OMN-24634).
_INSERT_ROW = f"""
    INSERT INTO {ROWS_TABLE}
        (row_id, ledger_id, row_ts, row_type, row_lane, tickets, raw_row, source,
         projected_at, ledger_seq, ledger_seq_provisional)
    VALUES ($1, $2, $3, $4, $5, $6::jsonb, $7, $8, $9, $10, $11)
    ON CONFLICT (row_id) DO UPDATE SET ledger_seq = EXCLUDED.ledger_seq,
        ledger_seq_provisional = EXCLUDED.ledger_seq_provisional
    WHERE ({ROWS_TABLE}.ledger_seq IS NULL OR {ROWS_TABLE}.ledger_seq_provisional)
      AND EXCLUDED.ledger_seq IS NOT NULL
"""

# OMN-23152: the unique index on (ledger_id, ledger_seq) refuses a second row for a held sequence.
# The writer judges the collision first, under the ledger's advisory lock, so a refusal is a recorded
# conflict and never a poison message that stalls the consumer.
_SEQ_HOLDER = f"""
    SELECT row_id FROM {ROWS_TABLE}
    WHERE ledger_id = $1 AND ledger_seq = $2 AND row_id <> $3
"""

_INSERT_SEQ_CONFLICT = f"""
    INSERT INTO {CONFLICTS_TABLE}
        (row_id, ledger_id, ledger_seq, held_row_id, raw_row, source, reason)
    VALUES ($1, $2, $3, $4, $5, $6, $7)
    ON CONFLICT (row_id) DO NOTHING
"""

# OMN-24634: the judge owns ledger_seq and counts it on its own, so the projection cannot know the
# judge's next number. A live row with no sequence takes the next number after the ledger's tip, under the
# same advisory lock every writer holds, and the row is marked provisional. When the judge then states a
# number a provisional row holds, the judge's number stands and the projection moves its own rows: the
# provisional rows at or above that number go, in their current order, to fresh numbers above the tip, so
# the provisional rows keep their arrival order relative to one another whatever the judge states. A
# provisional row below the stated number keeps its number (it still sorts before the moved ones). A
# redelivery finds its stored sequence first and keeps it.
_HELD_SEQ = f"SELECT ledger_seq FROM {ROWS_TABLE} WHERE row_id = $1"
_NEXT_SEQ = (
    f"SELECT COALESCE(MAX(ledger_seq), 0) + 1 FROM {ROWS_TABLE} WHERE ledger_id = $1"
)
_HOLDER_IS_PROVISIONAL = (
    f"SELECT ledger_seq_provisional FROM {ROWS_TABLE} WHERE row_id = $1"
)
# One statement: every new number is above the current tip, so the unique index never sees a collision
# mid-update, and the rank over the current ledger_seq keeps the rows' relative order.
_MOVE_PROVISIONAL = f"""
    WITH moving AS (
        SELECT row_id, row_number() OVER (ORDER BY ledger_seq) AS rank
        FROM {ROWS_TABLE}
        WHERE ledger_id = $1 AND ledger_seq_provisional AND ledger_seq >= $2
    ), tip AS (
        SELECT COALESCE(MAX(ledger_seq), 0) AS top FROM {ROWS_TABLE} WHERE ledger_id = $1
    )
    UPDATE {ROWS_TABLE} AS target SET ledger_seq = tip.top + moving.rank
    FROM moving, tip
    WHERE target.row_id = moving.row_id
    RETURNING target.row_id
"""

_ADVISORY_LOCK = "SELECT pg_advisory_xact_lock(hashtextextended($1, 0))"
ADVISORY_LOCK = _ADVISORY_LOCK

_OPEN_ENTITY = f"""
    INSERT INTO {STATE_TABLE}
        (entity_key, kind, lane, ticket, repo, pr, scope_to, scope_surface, until_at,
         detail, opened_at, opened_row_id, projected_at)
    VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13)
    ON CONFLICT (entity_key) DO UPDATE SET
        lane = EXCLUDED.lane, ticket = EXCLUDED.ticket, repo = EXCLUDED.repo,
        pr = EXCLUDED.pr, scope_to = EXCLUDED.scope_to,
        scope_surface = EXCLUDED.scope_surface, until_at = EXCLUDED.until_at,
        detail = EXCLUDED.detail, opened_at = EXCLUDED.opened_at,
        opened_row_id = EXCLUDED.opened_row_id, projected_at = EXCLUDED.projected_at
    WHERE {STATE_TABLE}.opened_at IS NULL
       OR ({STATE_TABLE}.opened_at, {STATE_TABLE}.opened_row_id)
          <= (EXCLUDED.opened_at, EXCLUDED.opened_row_id)
"""

_CLOSE_ENTITY = f"""
    INSERT INTO {STATE_TABLE} (entity_key, kind, closed_at, closed_row_id, projected_at)
    VALUES ($1, $2, $3, $4, $5)
    ON CONFLICT (entity_key) DO UPDATE SET
        closed_at = EXCLUDED.closed_at, closed_row_id = EXCLUDED.closed_row_id,
        projected_at = EXCLUDED.projected_at
    WHERE {STATE_TABLE}.closed_at IS NULL
       OR ({STATE_TABLE}.closed_at, {STATE_TABLE}.closed_row_id)
          <= (EXCLUDED.closed_at, EXCLUDED.closed_row_id)
"""

LATEST_TABLE = "omninode_internal.work_ledger_latest"

# OMN-23606: the newest row per (subject kind, subject, row type), guarded on (at, row_id) like the state ops, so a
# redelivered or reordered row cannot move an entry backwards.
_UPSERT_LATEST = f"""
    INSERT INTO {LATEST_TABLE}
        (subject_kind, subject, row_type, row_id, at, lane, ticket, pr, outcome, to_cell, projected_at)
    VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
    ON CONFLICT (subject_kind, subject, row_type) DO UPDATE SET
        row_id = EXCLUDED.row_id, at = EXCLUDED.at, lane = EXCLUDED.lane, ticket = EXCLUDED.ticket,
        pr = EXCLUDED.pr, outcome = EXCLUDED.outcome, to_cell = EXCLUDED.to_cell,
        projected_at = EXCLUDED.projected_at
    WHERE ({LATEST_TABLE}.at, {LATEST_TABLE}.row_id) <= (EXCLUDED.at, EXCLUDED.row_id)
"""

_READ_ROWS = f"SELECT row_id, ledger_id, raw_row, event_id, record, provenance_kind FROM {ROWS_TABLE} ORDER BY row_id"
_BACKFILL_ROW = f"""
    UPDATE {ROWS_TABLE} SET event_id = $2
    WHERE row_id = $1 AND (event_id IS NULL OR event_id = $2)
    RETURNING row_id
"""
_INSERT_TYPED_ROW = f"""
    INSERT INTO {ROWS_TABLE}
        (row_id, ledger_id, row_ts, row_type, row_lane, tickets, raw_row, source,
         projected_at, event_id, record, provenance_kind)
    VALUES ($1, $2, $3, $4, $5, $6::jsonb, $7, $8, $9, $10, $11, $12)
    ON CONFLICT (row_id) DO UPDATE SET
        event_id = EXCLUDED.event_id,
        record = COALESCE({ROWS_TABLE}.record, EXCLUDED.record),
        provenance_kind = COALESCE({ROWS_TABLE}.provenance_kind, EXCLUDED.provenance_kind)
    WHERE {ROWS_TABLE}.ledger_id = EXCLUDED.ledger_id
      AND {ROWS_TABLE}.raw_row = EXCLUDED.raw_row
      AND ({ROWS_TABLE}.event_id IS NULL OR {ROWS_TABLE}.event_id = EXCLUDED.event_id)
      AND ({ROWS_TABLE}.record IS NULL OR {ROWS_TABLE}.record = EXCLUDED.record)
      AND ({ROWS_TABLE}.provenance_kind IS NULL OR {ROWS_TABLE}.provenance_kind = EXCLUDED.provenance_kind)
    RETURNING row_id, event_id, record
"""
_UPSERT_QUESTION = f"""
    INSERT INTO {STATE_TABLE}
        (entity_key, kind, lane, detail, opened_at, opened_row_id,
         projected_at, question_status, question_event, record)
    VALUES ($1, 'question', $2, $3, $4, $5, $6, $7, $8, $9)
    ON CONFLICT (entity_key) DO UPDATE SET
        question_status = EXCLUDED.question_status,
        record = EXCLUDED.record, projected_at = EXCLUDED.projected_at
    WHERE CASE {STATE_TABLE}.question_status
          WHEN '{EnumQuestionStatus.ANSWERED.value}' THEN 2 WHEN '{EnumQuestionStatus.WITHDRAWN.value}' THEN 1 ELSE 0 END
       <= CASE EXCLUDED.question_status
          WHEN '{EnumQuestionStatus.ANSWERED.value}' THEN 2 WHEN '{EnumQuestionStatus.WITHDRAWN.value}' THEN 1 ELSE 0 END
"""

_T = TypeVar("_T")


class UnsequencedLiveRowError(PoisonEventError, WorkLedgerFoldError):
    """A live dual-write source row arrived with no ledger_seq and no declared way to order it (OMN-23488).

    A row of a source listed in ``sequence_required_sources`` is given its ledger_seq by the
    projection when the source is also in ``sequence_assigned_sources`` (OMN-24634). A listed
    source that is not assigned is refused before any database statement, so the runtime
    classifies it POISON and routes it to the poison DLQ topic. The backfill source
    (ledger-emit) is not listed and still projects unsequenced.
    """


class HandlerProjectionWorkLedger:
    """The PURE half: one row event in, its log record and state ops out."""

    rows_for_records = staticmethod(rows_for_records)
    fold_records = staticmethod(fold_records)

    def handle_records(
        self, request: ModelWorkLedgerProjectionRequest
    ) -> ModelWorkLedgerProjectionResult:
        """Pure typed projection entrypoint; core owns all state semantics."""
        return ModelWorkLedgerProjectionResult(
            rows=rows_for_records(request.records),
            state=fold_records(request.records, as_of=request.as_of),
        )

    def handle(self, request: ModelWorkLedgerFoldRequest) -> ModelWorkLedgerFoldResult:
        return fold_row(request)


def _op_args(op: ModelWorkLedgerStateOp, now: datetime) -> tuple[str, tuple[Any, ...]]:
    if op.op is EnumWorkLedgerStateOp.OPEN:
        return _OPEN_ENTITY, (
            op.entity_key,
            op.kind.value,
            op.lane,
            op.ticket,
            op.repo,
            op.pr,
            op.scope_to,
            op.scope_surface,
            op.until_at,
            op.detail,
            op.at,
            op.row_id,
            now,
        )
    return _CLOSE_ENTITY, (op.entity_key, op.kind.value, op.at, op.row_id, now)


def latest_args(entry: ModelWorkLedgerLatestEntry, now: datetime) -> tuple[Any, ...]:
    return (
        entry.subject_kind.value,
        entry.subject,
        entry.row_type,
        entry.row_id,
        entry.at,
        entry.lane,
        entry.ticket,
        entry.pr,
        entry.outcome,
        entry.to,
        now,
    )


async def persist_folded_row(
    conn: asyncpg.Connection,
    result: ModelWorkLedgerFoldResult,
    *,
    latest_row_types: frozenset[str],
    now: datetime,
    needs_seq: bool = False,
    stats: dict[str, int] | None = None,
) -> int:
    """Write one folded row, its state ops and its latest entries; the caller holds the transaction
    and the ledger's advisory lock. Returns rows written, 0 when the sequence is held by another row.

    The projection writer and the serve's database writer (OMN-19609) persist through this one path.
    ``needs_seq`` marks a live row with no ledger_seq: it takes a provisional number after the ledger's
    tip (OMN-24634). ``stats`` collects ``moved`` and ``newly_assigned`` for the caller's counters."""
    row = result.row
    provisional = False
    if needs_seq:
        held = await conn.fetchval(_HELD_SEQ, row.row_id)
        if held is None:
            held = await conn.fetchval(_NEXT_SEQ, row.ledger_id)
            if stats is not None:
                stats["newly_assigned"] = 1
        row = row.model_copy(update={"ledger_seq": int(held)})
        provisional = True
    if row.ledger_seq is not None:
        holder = await conn.fetchval(
            _SEQ_HOLDER, row.ledger_id, row.ledger_seq, row.row_id
        )
        if holder is not None:
            if not provisional and await conn.fetchval(_HOLDER_IS_PROVISIONAL, holder):
                # The judge's number outranks the projection's provisional one: the projection moves its
                # own rows (this one and the provisional rows after it, in order) above the tip and the
                # judge's row takes its number.
                moved_rows = await conn.fetch(
                    _MOVE_PROVISIONAL, row.ledger_id, row.ledger_seq
                )
                # The row being written may itself be among them: it is written with the judge's number.
                if stats is not None:
                    stats["moved"] += sum(
                        1
                        for moved_row in moved_rows
                        if moved_row["row_id"] != row.row_id
                    )
            else:
                await conn.execute(
                    _INSERT_SEQ_CONFLICT,
                    row.row_id,
                    row.ledger_id,
                    row.ledger_seq,
                    holder,
                    row.raw_row,
                    row.source,
                    SEQ_CONFLICT_REASON,
                )
                return 0
    await conn.execute(
        _INSERT_ROW,
        row.row_id,
        row.ledger_id,
        row.row_ts,
        row.row_type,
        row.row_lane,
        json.dumps(list(row.tickets)),
        row.raw_row,
        row.source,
        now,
        row.ledger_seq,
        provisional,
    )
    for op in result.ops:
        sql, args = _op_args(op, now)
        await conn.execute(sql, *args)
    # The latest-state table is derived from the row; the count stays the log row plus its state ops.
    for entry in latest_entries_for_row(row, latest_row_types):
        await conn.execute(_UPSERT_LATEST, *latest_args(entry, now))
    return 1 + len(result.ops)


class WorkLedgerProjectionWriter(BaseProjectionRunner):
    """The DURABLE half: calls the fold and persists its result."""

    #: In-process dispatch (rule 7a, trap two). The pool is opened and closed on
    #: the loop each message runs on, which is the lifetime the runtime can honour.
    onex_runtime_inprocess_dispatch = True

    def __init__(self, contract_path: Path | None = None) -> None:
        super().__init__()
        path = contract_path or Path(__file__).parent.parent / "contract.yaml"
        with open(path) as handle:
            self._contract: dict[str, Any] = yaml.safe_load(handle)
        self._config = ModelWorkLedgerProjectionConfig.model_validate(
            self._contract["work_ledger"]
        )
        self._dispatch_lock = threading.Lock()
        #: OMN-24634: counters of the live rows that arrived with no ledger_seq, kept for the life of the writer
        #: and published beside ``rows_upserted`` by ``project_request``. ``in`` counts every delivery of such a
        #: row when it arrives. Each delivery then settles as exactly one of: ``sequenced`` (a number newly
        #: assigned, committed), ``redelivered`` (the row already held its number, which was kept) or
        #: ``dead_lettered`` (refused before any write). A delivery that fails in the database settles as none,
        #: so ``in`` above the three outcomes together is a delivery that did not finish.
        self.unsequenced_live_rows_in = 0
        self.unsequenced_live_rows_sequenced = 0
        self.unsequenced_live_rows_redelivered = 0
        self.unsequenced_live_rows_dead_lettered = 0
        #: Provisional rows moved to fresh numbers because the judge stated a number one of them held (the
        #: row being written is never counted: it takes the judge's number, it is not moved).
        self.provisional_rows_moved = 0
        self._logged_sequence_counters: dict[str, int] = self.sequence_counters

    @property
    def sequence_counters(self) -> dict[str, int]:
        return {
            "unsequenced_live_rows_in": self.unsequenced_live_rows_in,
            "unsequenced_live_rows_sequenced": self.unsequenced_live_rows_sequenced,
            "unsequenced_live_rows_redelivered": self.unsequenced_live_rows_redelivered,
            "unsequenced_live_rows_dead_lettered": self.unsequenced_live_rows_dead_lettered,
            "provisional_rows_moved": self.provisional_rows_moved,
        }

    @property
    def poison_dlq_topics(self) -> list[str]:
        """OMN-23488: an escaped POISON row (an unsequenced live row) goes to the contract's DLQ."""
        return list(self._contract["event_bus"]["dlq_topics"])

    async def publish_dlq(self, topic: str, value: bytes) -> None:
        """Supply the runtime-owned publisher to the base-class DLQ path (as node_projection_hook_ledger does)."""
        publish = await self.get_publish_fn()
        if publish is None:
            raise RuntimeError(
                f"node_projection_work_ledger: no publisher for POISON DLQ topic {topic}"
                " -- the record cannot be quarantined"
            )
        await publish(topic, value)

    @property
    def topics(self) -> list[str]:
        return self.subscribe_topics

    @property
    def subscribe_topics(self) -> list[str]:
        declared = list(self._contract.get("event_bus", {}).get("subscribe_topics", []))
        if sorted(declared) != sorted(ALL_SUBSCRIBE_TOPICS):
            raise WorkLedgerFoldError(
                f"contract subscribe_topics disagree with contract_topics: {declared}"
            )
        return declared

    def project_request(self, request: ModelProjectionRequest) -> dict[str, Any]:
        """RuntimeLocal projection shim: one injected message, one write."""
        topics = self.subscribe_topics
        topic = request.topic_or(topics[0] if topics else "")
        meta = request.message_meta(topic)
        with self._dispatch_lock:
            try:
                written = self._run(
                    self._project_one_message(topic, request.payload, meta)
                )
            except Exception as err:
                # OMN-24634: the failure is logged here with its own type and message, as the top-level
                # error, before the runtime classifies it.
                logger.error(
                    "work-ledger projection failed on %s: %s: %s",
                    topic,
                    type(err).__name__,
                    err,
                    exc_info=err,
                )
                # A refused delivery moves a counter too (dead_lettered, or ``in`` with no outcome).
                self._log_sequence_counters()
                raise
        # ``rows_upserted`` is the key the runtime's write-path guard reads; the sequence counters ride
        # beside it as running totals of this writer. The runtime prints the rest of this result at DEBUG, so
        # the counters are also logged at INFO whenever one of them changes: that line is the operator reading.
        self._log_sequence_counters()
        return {"rows_upserted": written, **self.sequence_counters}

    def _log_sequence_counters(self) -> None:
        """Log the sequence counters at INFO when any of them changed since the last line (OMN-24634)."""
        counters = self.sequence_counters
        if counters != self._logged_sequence_counters:
            self._logged_sequence_counters = counters
            logger.info(
                "work-ledger projection sequence counters: %s",
                " ".join(f"{name}={value}" for name, value in counters.items()),
            )

    async def _project_one_message(
        self, topic: str, data: dict[str, Any], meta: MessageMeta
    ) -> int:
        self._refuse_real_dsn_under_test()
        try:
            await self.db.connect()
            return await self._project_and_report(topic, data, meta)
        finally:
            await self._stop_producer()
            await self.db.close()

    @staticmethod
    def _run(coro: Coroutine[Any, Any, _T]) -> _T:
        # OMN-24634: the loop probe sits outside the except block. Running the coroutine inside
        # ``except RuntimeError`` chained every projection failure to "no running event loop" as its
        # context, which buried the real cause (UnsequencedLiveRowError) in the traceback.
        try:
            asyncio.get_running_loop()
            running = True
        except RuntimeError:
            running = False
        if not running:
            return asyncio.run(coro)
        with ThreadPoolExecutor(max_workers=1) as pool:
            return pool.submit(asyncio.run, coro).result()

    def _refuse_real_dsn_under_test(self) -> None:
        """Judged before any connect or statement: a test process never writes the real DSN."""
        HandlerWorkLedgerWriteGuard.check_dsn(str(getattr(self._db, "dsn", "") or ""))

    async def project_event(
        self, topic: str, data: dict[str, Any], meta: MessageMeta
    ) -> bool:
        await self._project_and_report(topic, data, meta)
        return True

    async def _project_and_report(
        self, topic: str, data: dict[str, Any], meta: MessageMeta
    ) -> int:
        """Fold, then write the log record and each state op. Returns rows written."""
        self._refuse_real_dsn_under_test()
        if topic == TOPIC_ACCEPTED_ROW:
            return await self._project_accepted(data)
        if topic in TYPED_SUBSCRIBE_TOPICS:
            return await self._project_typed(topic, data)
        if topic not in SUBSCRIBE_TOPICS:
            raise WorkLedgerFoldError(f"unsubscribed topic {topic!r}")
        request = ModelWorkLedgerFoldRequest.model_validate(data)
        return await self._project_fold_request(request, data)

    async def _project_accepted(self, data: dict[str, Any]) -> int:
        """One row off the accepted-row topic (OMN-25630, L12): the only topic the projection subscribes to.

        A row first emitted typed is written through the typed path with its core record; every other row is
        folded from its raw text, exactly as the old v1 topics were. A live row with no ``ledger_seq`` was never
        judged and is refused to the poison dead-letter topic; a bootstrap row keeps its sequence null.
        """
        event = ModelAcceptedRowEvent.model_validate(strip_runner_injected_keys(data))
        if event.ledger_id != self._config.ledger_id:
            raise WorkLedgerFoldError("configured ledger_id mismatch")
        if event.source is EnumAcceptedRowSource.LIVE and event.ledger_seq is None:
            raise UnsequencedLiveRowError(
                f"unsequenced-live-row: a live accepted row requires a ledger_seq; row_id {event.row_id}"
            )
        if event.row_id != work_ledger_row_id(event.raw_row):
            raise WorkLedgerFoldError("accepted row_id is not the hash of its raw_row")
        if event.typed is not None:
            if event.typed.row_id != event.row_id:
                raise WorkLedgerFoldError(
                    "accepted row_id differs from its typed row_id"
                )
            return await self._project_typed_inbound(event.typed)
        request = ModelWorkLedgerFoldRequest(
            raw_row=event.raw_row,
            ledger_id=event.ledger_id,
            source=event.source.value,
            ledger_seq=event.ledger_seq,
        )
        return await self._project_fold_request(request, {})

    async def _project_fold_request(
        self, request: ModelWorkLedgerFoldRequest, data: dict[str, Any]
    ) -> int:
        if request.ledger_id != self._config.ledger_id:
            raise WorkLedgerFoldError("configured ledger_id mismatch")
        result = fold_row(request)
        needs_seq = (
            result.row.ledger_seq is None
            and result.row.source in self._config.sequence_required_sources
        )
        if needs_seq:
            self.unsequenced_live_rows_in += 1
        if (
            needs_seq
            and result.row.source not in self._config.sequence_assigned_sources
        ):
            # No declared way to order this source: counted, refused to the poison DLQ with its reason.
            self.unsequenced_live_rows_dead_lettered += 1
            raise UnsequencedLiveRowError(
                f"unsequenced-live-row: source {result.row.source!r} requires a "
                f"ledger_seq and is not in sequence_assigned_sources; row_id {result.row.row_id}"
            )
        expected_id = str(work_ledger_event_id(result.row.ledger_id, result.row.row_id))
        if data.get("event_id") is not None and str(data["event_id"]) not in {
            expected_id,
            result.row.row_id,
        }:
            raise WorkLedgerFoldError(
                "legacy event_id must match canonical UUID5 or exact historical source hash"
            )
        now = datetime.now(UTC)
        stats: dict[str, int] = {"moved": 0, "newly_assigned": 0}
        async with self._db.pool.acquire() as conn, conn.transaction():
            await conn.execute(_ADVISORY_LOCK, f"work-ledger:{request.ledger_id}")
            written = await persist_folded_row(
                conn,
                result,
                latest_row_types=self._config.latest_row_types,
                now=now,
                needs_seq=needs_seq,
                stats=stats,
            )
        # Counted after the transaction committed: a failed write leaves no count behind.
        if written:
            self.provisional_rows_moved += stats["moved"]
            if needs_seq and stats["newly_assigned"]:
                self.unsequenced_live_rows_sequenced += 1
            elif needs_seq:
                self.unsequenced_live_rows_redelivered += 1
        return written

    def _validated_rows(
        self, rows: list[dict[str, Any]]
    ) -> list[tuple[dict[str, Any], Any]]:
        """Validate the complete legacy grain before issuing any backfill write."""
        validated = []
        for row in rows:
            if row["ledger_id"] != self._config.ledger_id:
                raise WorkLedgerFoldError(
                    "configured ledger_id mismatch during reconciliation"
                )
            if (
                row["raw_row"] != row["raw_row"].strip()
                or work_ledger_row_id(row["raw_row"]) != row["row_id"]
            ):
                raise WorkLedgerFoldError(
                    "changed normalized source row during reconciliation"
                )
            if row["record"] is None:
                event_id = work_ledger_event_id(row["ledger_id"], row["row_id"])
            else:
                record = parse_work_ledger_line(row["record"])
                if dump_work_ledger_line(record) != row["record"]:
                    raise WorkLedgerFoldError("noncanonical stored core record")
                event_id = record.event.event_id
                if row[
                    "provenance_kind"
                ] == "markdown" and event_id != work_ledger_event_id(
                    row["ledger_id"], row["row_id"]
                ):
                    raise WorkLedgerFoldError("stored markdown event_id mismatch")
                if row["provenance_kind"] not in {"markdown", "typed"}:
                    raise WorkLedgerFoldError(
                        "stored core record has no typed provenance"
                    )
            if row["event_id"] is not None and str(row["event_id"]) != str(event_id):
                raise WorkLedgerFoldError("stored row_id/event_id mismatch")
            validated.append((row, event_id))
        return validated

    async def _project_typed(self, topic: str, data: dict[str, Any]) -> int:
        inbound = ModelWorkLedgerProjectionInbound.model_validate(
            strip_runner_injected_keys(data)
        )
        row_type = EnumLedgerRowType(ROW_TYPE_BY_KIND[inbound.event.kind])
        if topic != row_type.typed_topic:
            raise WorkLedgerFoldError("typed work-ledger topic/type mismatch")
        return await self._project_typed_inbound(inbound)

    async def _project_typed_inbound(
        self, inbound: ModelWorkLedgerProjectionInbound
    ) -> int:
        if inbound.ledger_id != self._config.ledger_id:
            raise WorkLedgerFoldError("configured ledger_id mismatch")
        row_type = EnumLedgerRowType(ROW_TYPE_BY_KIND[inbound.event.kind])
        async with self._db.pool.acquire() as conn, conn.transaction():
            # All writers for this configured ledger see a serial canonical set.
            await conn.execute(_ADVISORY_LOCK, f"work-ledger:{inbound.ledger_id}")
            return await self._persist_typed(conn, inbound, row_type)

    async def _reconcile_rows(self, conn: asyncpg.Connection) -> None:
        prior_rows = [dict(row) for row in await conn.fetch(_READ_ROWS)]
        for row, event_id in self._validated_rows(prior_rows):
            if row["event_id"] is None:
                backfilled = await conn.fetch(_BACKFILL_ROW, row["row_id"], event_id)
                if not backfilled:
                    raise WorkLedgerFoldError("concurrent reconciliation conflict")

    async def _persist_typed(
        self,
        conn: asyncpg.Connection,
        inbound: ModelWorkLedgerProjectionInbound,
        row_type: EnumLedgerRowType,
    ) -> int:
        await self._reconcile_rows(conn)
        record = inbound.to_record()
        canonical = dump_work_ledger_line(record)
        returned = await conn.fetch(
            _INSERT_TYPED_ROW,
            inbound.row_id,
            inbound.ledger_id,
            inbound.event.emitted_at,
            row_type.value,
            inbound.event.actor.actor_key,
            json.dumps([inbound.event.ticket_id] if inbound.event.ticket_id else []),
            inbound.raw_row,
            inbound.source,
            datetime.now(UTC),
            inbound.event_id,
            canonical,
            inbound.provenance_kind,
        )
        if not returned:
            raise WorkLedgerFoldError(
                "conflicting immutable row_id/provenance/canonical record"
            )
        records = [
            parse_work_ledger_line(row["record"])
            for row in await conn.fetch(_READ_ROWS)
            if row["record"] is not None
        ]
        state = fold_records(records)
        for question in state.questions:
            await conn.execute(
                _UPSERT_QUESTION,
                f"question:{question.question.event_id}",
                question.question.actor.actor_key,
                question.question.question,
                question.question.emitted_at,
                str(question.question.event_id),
                datetime.now(UTC),
                question.status.value,
                question.question.event_id,
                question.model_dump_json(),
            )
        return len(returned) + len(state.questions)


__all__: list[str] = [
    "ADVISORY_LOCK",
    "HandlerProjectionWorkLedger",
    "UnsequencedLiveRowError",
    "WorkLedgerProjectionWriter",
    "persist_folded_row",
]
