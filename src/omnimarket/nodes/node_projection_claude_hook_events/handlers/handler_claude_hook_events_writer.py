# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Projection writer for captured Claude Code hook events (OMN-19513).

The effect-class half of the rule-7a pair. The runtime calls this, once per
consumed message. It resolves the one fact the fold cannot know -- which agent
made an earlier tool call -- by reading the table it owns, calls the fold, and
persists what the fold derived. It holds no rule of its own: the parent rule,
the span contribution and the out-of-order repair are all the fold's.

Both ways to get a projection writer wrong produce the SAME silent symptom
(every message consumed, offsets committed, zero rows, nothing raised): a pure
definition-B entry on the projection arm, and a runner-shaped class that does
not declare in-process dispatch. Both are pinned by tests.

Idempotency, by construction rather than by assumption:

* the event row is keyed on the producer's deterministic ``event_id``. A
  redelivery only fills a missing producer sequence from before OMN-21334;
* the span is an upsert whose ``tool_call_count`` is RECOUNTED from the event
  table in the same statement, never incremented, so a redelivered
  ``PostToolUse`` cannot count twice;
* a known parent replaces an ``unknown`` one and is never replaced by one.
"""

from __future__ import annotations

import json
import threading
import time
from concurrent.futures import Future
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from omnimarket.enums.enum_projection_noop_reason import (
    NOOP_REASON_KEY,
    EnumProjectionNoopReason,
)
from omnimarket.handlers.writer_pool_host import (
    WriterPoolHost,
    build_pool_adapter,
    load_writer_pool_settings,
)
from omnimarket.models.model_projection_request import ModelProjectionRequest
from omnimarket.models.model_writer_pool_settings import ModelWriterPoolSettings
from omnimarket.nodes.node_projection_claude_hook_events.handlers.handler_projection_claude_hook_events import (
    HandlerProjectionClaudeHookEvents,
)
from omnimarket.nodes.node_projection_claude_hook_events.models import (
    ModelChildParentRepair,
    ModelClaudeAgentSpanUpdate,
    ModelClaudeHookEventRow,
    ModelClaudeHookEventWire,
    ModelClaudeHookProjectionRequest,
    ModelKnownParentToolCall,
)
from omnimarket.projection.runner import (
    BaseProjectionRunner,
    MessageMeta,
)

TABLE_EVENTS = "omninode_internal.claude_hook_events"
TABLE_SPANS = "omninode_internal.claude_agent_spans"

# The spawning call, if it has been written. A tool_use_id is unique within a
# session, so one row at most can match; LIMIT 1 states that rather than
# relying on it.
_SELECT_PARENT_CALL = f"""
    SELECT agent_id FROM {TABLE_EVENTS}
    WHERE session_id = $1
      AND tool_use_id = $2
      AND hook_event_name = 'PreToolUse'
    LIMIT 1
"""

_INSERT_EVENT = f"""
    INSERT INTO {TABLE_EVENTS} AS existing (
        event_id, session_id, agent_id, is_subagent, agent_type,
        parent_tool_use_id, parent_agent_id, workflow_run_id, spawn_depth,
        hook_event_name, tool_use_id, tool_name, prompt_id, turn_id,
        correlation_id, causation_id, emitted_at, payload, content_ref_ids,
        source_topic, goal_id, parent_goal_id, lane, model, host, exit_code,
        guard, refusal_reason, input_tokens, output_tokens,
        cache_creation_input_tokens, cache_read_input_tokens,
        assistant_message_count, producer_seq, actor, ingested_at
    )
    VALUES (
        $1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14,
        $15, $16, $17, $18::jsonb, $19, $20, $21, $22, $23, $24, $25, $26,
        $27, $28, $29, $30, $31, $32, $33, $34, $35, NOW()
    )
    ON CONFLICT (event_id) DO UPDATE SET
        producer_seq = COALESCE(existing.producer_seq, EXCLUDED.producer_seq),
        actor = COALESCE(existing.actor, EXCLUDED.actor)
    WHERE (existing.producer_seq IS NULL AND EXCLUDED.producer_seq IS NOT NULL)
       OR (existing.actor IS NULL AND EXCLUDED.actor IS NOT NULL)
    RETURNING event_id, projection_cursor, ingested_at,
              (xmax = 0) AS event_inserted
"""

# Recount, never increment: the count is a function of the event rows, so
# replaying any event converges on the same number.
_UPSERT_SPAN = f"""
    INSERT INTO {TABLE_SPANS} AS s (
        session_id, agent_id, agent_type, parent_tool_use_id, parent_agent_id,
        parent_resolution, workflow_run_id, spawn_depth, started_at, stopped_at,
        model, description, workflow_phase,
        tool_call_count, first_seen_at, updated_at
    )
    VALUES (
        $1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13,
        (
            SELECT count(*)::integer FROM {TABLE_EVENTS} e
            WHERE e.session_id = $1
              AND e.agent_id = $2
              AND e.hook_event_name IN ('PostToolUse', 'PostToolUseFailure')
        ),
        NOW(), NOW()
    )
    ON CONFLICT (session_id, agent_id) DO UPDATE SET
        agent_type = COALESCE(s.agent_type, EXCLUDED.agent_type),
        model = COALESCE(s.model, EXCLUDED.model),
        description = COALESCE(s.description, EXCLUDED.description),
        workflow_phase = COALESCE(s.workflow_phase, EXCLUDED.workflow_phase),
        parent_tool_use_id = COALESCE(s.parent_tool_use_id, EXCLUDED.parent_tool_use_id),
        workflow_run_id = COALESCE(s.workflow_run_id, EXCLUDED.workflow_run_id),
        spawn_depth = COALESCE(s.spawn_depth, EXCLUDED.spawn_depth),
        parent_agent_id = CASE
            WHEN s.parent_resolution = 'unknown'
                 AND EXCLUDED.parent_resolution <> 'unknown'
            THEN EXCLUDED.parent_agent_id
            ELSE s.parent_agent_id
        END,
        parent_resolution = CASE
            WHEN s.parent_resolution = 'unknown'
                 AND EXCLUDED.parent_resolution <> 'unknown'
            THEN EXCLUDED.parent_resolution
            ELSE s.parent_resolution
        END,
        started_at = LEAST(s.started_at, EXCLUDED.started_at),
        stopped_at = GREATEST(s.stopped_at, EXCLUDED.stopped_at),
        tool_call_count = EXCLUDED.tool_call_count,
        updated_at = NOW()
    RETURNING session_id, agent_id, parent_resolution, tool_call_count,
              projection_cursor
"""

# The out-of-order repair: a child span written before its spawning call.
_REPAIR_CHILD_SPANS = f"""
    UPDATE {TABLE_SPANS}
    SET parent_agent_id = $3, parent_resolution = $4, updated_at = NOW()
    WHERE session_id = $1
      AND parent_tool_use_id = $2
      AND parent_resolution = 'unknown'
    RETURNING agent_id
"""

_REPAIR_CHILD_EVENTS = f"""
    UPDATE {TABLE_EVENTS}
    SET parent_agent_id = $3
    WHERE session_id = $1
      AND parent_tool_use_id = $2
      AND parent_agent_id IS DISTINCT FROM $3
    RETURNING event_id
"""


# --- The batch path (OMN-19513) -------------------------------------------
#
# The runtime hands the writer one message per call and runs several calls at
# once. The writer coalesces the calls in flight into one batch (see
# ``_BatchWindow``), and a batch is written by three statements, however many
# events it holds, each taking ONE jsonb document: the table's own row type
# types every column, so the statements carry no per-column cast list and the
# document is the only parameter.
_EVENT_COLUMNS = (
    "event_id", "session_id", "agent_id", "is_subagent", "agent_type",
    "parent_tool_use_id", "parent_agent_id", "workflow_run_id", "spawn_depth",
    "hook_event_name", "tool_use_id", "tool_name", "prompt_id", "turn_id",
    "correlation_id", "causation_id", "emitted_at", "payload",
    "content_ref_ids", "source_topic", "goal_id", "parent_goal_id", "lane",
    "model", "host", "exit_code", "guard", "refusal_reason", "input_tokens",
    "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens",
    "assistant_message_count", "producer_seq", "actor",
)  # fmt: skip

_SELECT_PARENT_CALLS_BATCH = f"""
    SELECT DISTINCT ON (e.session_id, e.tool_use_id)
           e.session_id, e.tool_use_id, e.agent_id
    FROM {TABLE_EVENTS} e
    JOIN unnest($1::text[], $2::text[]) AS wanted(session_id, tool_use_id)
      ON e.session_id = wanted.session_id
     AND e.tool_use_id = wanted.tool_use_id
    WHERE e.hook_event_name = 'PreToolUse'
"""

_INSERT_EVENTS_BATCH = f"""
    INSERT INTO {TABLE_EVENTS} AS existing ({", ".join(_EVENT_COLUMNS)}, ingested_at)
    SELECT {", ".join(f"r.{name}" for name in _EVENT_COLUMNS)}, NOW()
    FROM jsonb_populate_recordset(NULL::{TABLE_EVENTS}, $1::jsonb) AS r
    ON CONFLICT (event_id) DO UPDATE SET
        producer_seq = COALESCE(existing.producer_seq, EXCLUDED.producer_seq),
        actor = COALESCE(existing.actor, EXCLUDED.actor)
    WHERE (existing.producer_seq IS NULL AND EXCLUDED.producer_seq IS NOT NULL)
       OR (existing.actor IS NULL AND EXCLUDED.actor IS NOT NULL)
    RETURNING event_id, projection_cursor, ingested_at,
              (xmax = 0) AS event_inserted
"""

# The same merge as ``_UPSERT_SPAN``, once per distinct (session, agent) of the
# batch. The batch's contributions to one span are merged in Python first
# (``_merge_spans``), because ON CONFLICT cannot touch one row twice.
_UPSERT_SPANS_BATCH = f"""
    INSERT INTO {TABLE_SPANS} AS s (
        session_id, agent_id, agent_type, parent_tool_use_id, parent_agent_id,
        parent_resolution, workflow_run_id, spawn_depth, started_at, stopped_at,
        model, description, workflow_phase,
        tool_call_count, first_seen_at, updated_at
    )
    SELECT
        r.session_id, r.agent_id, r.agent_type, r.parent_tool_use_id,
        r.parent_agent_id, r.parent_resolution, r.workflow_run_id,
        r.spawn_depth, r.started_at, r.stopped_at,
        r.model, r.description, r.workflow_phase,
        (
            SELECT count(*)::integer FROM {TABLE_EVENTS} e
            WHERE e.session_id = r.session_id
              AND e.agent_id = r.agent_id
              AND e.hook_event_name IN ('PostToolUse', 'PostToolUseFailure')
        ),
        NOW(), NOW()
    FROM jsonb_populate_recordset(NULL::{TABLE_SPANS}, $1::jsonb) AS r
    ON CONFLICT (session_id, agent_id) DO UPDATE SET
        agent_type = COALESCE(s.agent_type, EXCLUDED.agent_type),
        model = COALESCE(s.model, EXCLUDED.model),
        description = COALESCE(s.description, EXCLUDED.description),
        workflow_phase = COALESCE(s.workflow_phase, EXCLUDED.workflow_phase),
        parent_tool_use_id = COALESCE(s.parent_tool_use_id, EXCLUDED.parent_tool_use_id),
        workflow_run_id = COALESCE(s.workflow_run_id, EXCLUDED.workflow_run_id),
        spawn_depth = COALESCE(s.spawn_depth, EXCLUDED.spawn_depth),
        parent_agent_id = CASE
            WHEN s.parent_resolution = 'unknown'
                 AND EXCLUDED.parent_resolution <> 'unknown'
            THEN EXCLUDED.parent_agent_id
            ELSE s.parent_agent_id
        END,
        parent_resolution = CASE
            WHEN s.parent_resolution = 'unknown'
                 AND EXCLUDED.parent_resolution <> 'unknown'
            THEN EXCLUDED.parent_resolution
            ELSE s.parent_resolution
        END,
        started_at = LEAST(s.started_at, EXCLUDED.started_at),
        stopped_at = GREATEST(s.stopped_at, EXCLUDED.stopped_at),
        tool_call_count = EXCLUDED.tool_call_count,
        updated_at = NOW()
    RETURNING session_id, agent_id, parent_resolution, tool_call_count,
              projection_cursor
"""

#: Most messages one batch holds. The runtime bounds the messages in flight
#: (the contract's ``consume_concurrency``); this bounds one flush.
MAX_BATCH = 64

#: How long the first message of a batch waits for others to join it. A flush
#: costs a few milliseconds, so this is the whole latency the batch adds.
DEFAULT_BATCH_WINDOW_SECONDS = 0.02


def _event_document(row: ModelClaudeHookEventRow) -> dict[str, Any]:
    document = row.model_dump(mode="json")
    return {name: document[name] for name in _EVENT_COLUMNS}


def _span_document(span: ModelClaudeAgentSpanUpdate) -> dict[str, Any]:
    document = span.model_dump(mode="json")
    document["started_at"] = document.pop("seen_at")
    return document


def _merge_spans(first: dict[str, Any], later: dict[str, Any]) -> dict[str, Any]:
    """Fold two contributions to one span exactly as ``_UPSERT_SPAN`` would in turn."""
    merged = dict(first)
    for key in (
        "agent_type",
        "model",
        "description",
        "workflow_phase",
        "parent_tool_use_id",
        "workflow_run_id",
        "spawn_depth",
    ):
        if merged[key] is None:
            merged[key] = later[key]
    if (
        merged["parent_resolution"] == "unknown"
        and later["parent_resolution"] != "unknown"
    ):
        merged["parent_agent_id"] = later["parent_agent_id"]
        merged["parent_resolution"] = later["parent_resolution"]

    def _at(value: str) -> datetime:
        return datetime.fromisoformat(value)

    if _at(later["started_at"]) < _at(merged["started_at"]):
        merged["started_at"] = later["started_at"]
    stops = [v for v in (merged["stopped_at"], later["stopped_at"]) if v is not None]
    merged["stopped_at"] = max(stops, key=_at) if stops else None
    return merged


@dataclass
class _Pending:
    """One message waiting for the batch it will be written in."""

    topic: str
    data: dict[str, Any]
    outcome: Future[dict[str, Any]] = field(default_factory=Future)


def _event_params(row: ModelClaudeHookEventRow) -> tuple[Any, ...]:
    return (
        row.event_id,
        row.session_id,
        row.agent_id,
        row.is_subagent,
        row.agent_type,
        row.parent_tool_use_id,
        row.parent_agent_id,
        row.workflow_run_id,
        row.spawn_depth,
        row.hook_event_name.value,
        row.tool_use_id,
        row.tool_name,
        row.prompt_id,
        row.turn_id,
        row.correlation_id,
        row.causation_id,
        row.emitted_at,
        json.dumps(row.payload, sort_keys=True, separators=(",", ":")),
        list(row.content_ref_ids),
        row.source_topic,
        row.goal_id,
        row.parent_goal_id,
        row.lane,
        row.model,
        row.host,
        row.exit_code,
        row.guard,
        row.refusal_reason,
        row.input_tokens,
        row.output_tokens,
        row.cache_creation_input_tokens,
        row.cache_read_input_tokens,
        row.assistant_message_count,
        row.producer_seq,
        row.actor,
    )


def _span_params(span: ModelClaudeAgentSpanUpdate) -> tuple[Any, ...]:
    return (
        span.session_id,
        span.agent_id,
        span.agent_type,
        span.parent_tool_use_id,
        span.parent_agent_id,
        span.parent_resolution.value,
        span.workflow_run_id,
        span.spawn_depth,
        span.seen_at,
        span.stopped_at,
        span.model,
        span.description,
        span.workflow_phase,
    )


def _repair_params(repair: ModelChildParentRepair) -> tuple[Any, ...]:
    return (
        repair.session_id,
        repair.parent_tool_use_id,
        repair.parent_agent_id,
        repair.parent_resolution.value,
    )


class ClaudeHookEventsProjectionWriter(BaseProjectionRunner):
    """Projects ``onex.evt.omniclaude.hook-event.v1`` into the two tables.

    ``Writer``, not ``Runner``: the OMN-14350 type-word ratchet hard-fails
    ``Runner`` in a class name and its allowlist may only shrink.
    """

    #: Dispatched IN-PROCESS by the runtime auto-wiring, once per consumed
    #: message. Declaring it is a promise that every loop-bound resource lives
    #: on the one loop the writer's pool host runs. Undeclared, the
    #: shared runtime treats this as a standalone runner and never dispatches
    #: it, and no dedicated writer Deployment exists for this node: zero rows,
    #: no error.
    onex_runtime_inprocess_dispatch = True

    #: Every statement runs on the one loop of this writer's pool host, so
    #: messages in flight share nothing across loops. Without this the runtime's
    #: ``owned_database_gate`` sees ``self.db`` (connect and close) and admits
    #: one message at a time, so every batch is a batch of one: the dev lane
    #: drained 0.41 records a second against 2.3 arriving (OMN-19513).
    onex_projection_single_loop_database = True

    def __init__(
        self,
        contract_path: Path | None = None,
        pool_settings: ModelWriterPoolSettings | None = None,
        batch_window_seconds: float = DEFAULT_BATCH_WINDOW_SECONDS,
    ) -> None:
        super().__init__()
        self._batch_window_seconds = batch_window_seconds
        self._batch_lock = threading.Lock()
        self._waiting: list[_Pending] = []
        self._flushing = False
        _path = contract_path or Path(__file__).parent.parent / "contract.yaml"
        with open(_path) as handle:
            self._contract: dict[str, Any] = yaml.safe_load(handle)
        self._derive = HandlerProjectionClaudeHookEvents()
        # The pool is sized by the contract's writer_pool, and opened by the
        # first message because the runtime binds the DSN after construction.
        self._pool_host = WriterPoolHost(
            "claude_hook_events_writer",
            lambda: build_pool_adapter(self.db, self._pool_host.settings),
            pool_settings
            or load_writer_pool_settings("node_projection_claude_hook_events"),
        )

    def start_pool(self) -> None:
        """Open the one pool now rather than on the first message."""
        self._pool_host.start()

    def close_pool(self) -> None:
        """Close the pool; a message after this raises ``WriterPoolClosedError``."""
        self._pool_host.close()

    @property
    def subscribe_topics(self) -> list[str]:
        return list(self._contract.get("event_bus", {}).get("subscribe_topics", []))

    @property
    def topics(self) -> list[str]:
        return self.subscribe_topics

    @property
    def poison_dlq_topics(self) -> list[str]:
        return list(self._contract.get("event_bus", {}).get("dlq_topics", []))

    def project_request(self, request: ModelProjectionRequest) -> dict[str, Any]:
        """RuntimeLocal handler protocol shim: one message on the writer's one pool.

        The mapping carries a real row count, which the runtime's write-path
        guard reads: a redelivered main-thread event writes nothing and says
        so, rather than acknowledging a write that did not happen.

        The contract declares ``consume_concurrency``, so the runtime may run
        several messages at once, each on its own worker thread. The first
        message to arrive writes every message then in flight as one batch
        (OMN-19513: one parent lookup, one event insert and one span upsert for
        the lot, where each message used to cost its own), on the pool host's
        one loop and one connection; the others wait for their own outcome. A
        pool belongs to the loop that opened it, which is why every statement
        runs there: on the dev lane on 2026-10-22, messages that shared an
        adapter but opened loops of their own closed each other's pool
        (``call connect() first``, ``pool is closed``; OMN-19513), and opening
        a pool per message instead cost a connect each (OMN-23257).
        """
        topics = self.subscribe_topics
        topic = request.topic_or(topics[0] if topics else "")
        pending = _Pending(topic=topic, data=request.payload)
        with self._batch_lock:
            self._waiting.append(pending)
            leads = not self._flushing
            self._flushing = True
        if leads:
            self._flush_until_empty()
        return pending.outcome.result()

    def _flush_until_empty(self) -> None:
        """The first message in becomes the leader: it writes everyone's batch.

        The leader holds the one connection while it writes; the other
        messages in flight only wait on their own outcome, so a batch costs one
        connection however many messages it holds.
        """
        try:
            while True:
                deadline = time.monotonic() + self._batch_window_seconds
                while time.monotonic() < deadline:
                    with self._batch_lock:
                        if len(self._waiting) >= MAX_BATCH:
                            break
                    time.sleep(0.002)
                with self._batch_lock:
                    batch = self._waiting[:MAX_BATCH]
                    del self._waiting[:MAX_BATCH]
                    if not batch:
                        self._flushing = False
                        return
                self._flush(batch)
        except BaseException as exc:
            with self._batch_lock:
                stranded, self._waiting = self._waiting, []
                self._flushing = False
            for pending in stranded:
                if not pending.outcome.done():
                    pending.outcome.set_exception(exc)
            raise

    def _flush(self, batch: list[_Pending]) -> None:
        # A malformed event raises ValidationError, before any write. The
        # runtime classifies that as POISON and routes the raw message to the
        # contract's DLQ; it is never logged and dropped. It fails alone: the
        # events beside it in the batch are written.
        valid: list[tuple[_Pending, ModelClaudeHookEventWire]] = []
        for pending in batch:
            try:
                valid.append(
                    (pending, ModelClaudeHookEventWire.model_validate(pending.data))
                )
            except ValidationError as exc:
                pending.outcome.set_exception(exc)
        if not valid:
            return
        try:
            results = self._pool_host.run(
                lambda db: self._project_batch(
                    db, [(p.topic, event) for p, event in valid]
                )
            )
        except BaseException as exc:
            for pending, _ in valid:
                pending.outcome.set_exception(exc)
            return
        for (pending, _), result in zip(valid, results, strict=True):
            pending.outcome.set_result(result)

    async def project_event(
        self, topic: str, data: dict[str, Any], meta: MessageMeta
    ) -> bool:
        """Standalone-runner entrypoint: project one message, report success."""
        await self._project(self.db, topic, data)
        return True

    async def _project(
        self, db: Any, topic: str, data: dict[str, Any]
    ) -> dict[str, Any]:
        # A malformed event raises ValidationError here, before any write. The
        # runtime classifies that as POISON and routes the raw message to the
        # contract's DLQ; it is never logged and dropped.
        event = ModelClaudeHookEventWire.model_validate(data)

        known: tuple[ModelKnownParentToolCall, ...] = ()
        parent_tool_use_id = event.lineage.parent_tool_use_id
        if parent_tool_use_id is not None:
            found = await db.execute(
                _SELECT_PARENT_CALL, event.lineage.session_id, parent_tool_use_id
            )
            known = tuple(
                ModelKnownParentToolCall(
                    session_id=event.lineage.session_id,
                    tool_use_id=parent_tool_use_id,
                    agent_id=row["agent_id"],
                )
                for row in found
            )

        result = self._derive.handle(
            ModelClaudeHookProjectionRequest(
                event=event,
                known_parent_calls=known,
                source_topic=topic or None,
            )
        )

        inserted = await db.execute(_INSERT_EVENT, *_event_params(result.event_row))
        rows_upserted = len(inserted)

        span_row: dict[str, Any] | None = None
        if result.span_update is not None:
            returned = await db.execute(_UPSERT_SPAN, *_span_params(result.span_update))
            rows_upserted += len(returned)
            span_row = dict(returned[0]) if returned else None

        repaired_spans = 0
        if result.resolves_children is not None:
            params = _repair_params(result.resolves_children)
            spans = await db.execute(_REPAIR_CHILD_SPANS, *params)
            events = await db.execute(_REPAIR_CHILD_EVENTS, *params[:3])
            repaired_spans = len(spans)
            rows_upserted += len(spans) + len(events)

        row = result.event_row
        return {
            "rows_upserted": rows_upserted,
            "event_inserted": bool(
                inserted and inserted[0].get("event_inserted", True)
            ),
            "event_id": str(row.event_id),
            "session_id": row.session_id,
            "agent_id": row.agent_id,
            "hook_event_name": row.hook_event_name.value,
            "parent_resolution": (
                span_row["parent_resolution"] if span_row is not None else None
            ),
            "repaired_child_spans": repaired_spans,
        }

    async def _project_batch(
        self,
        db: Any,
        items: list[tuple[str, ModelClaudeHookEventWire]],
    ) -> list[dict[str, Any]]:
        """Write the events of one batch with one lookup, one insert and one span upsert.

        The rows are the ones the one-message path writes. A child whose parent
        is in the same batch is not found by the lookup (it is not written yet)
        and is repaired by the parent's own ``resolves_children`` after the
        inserts, as when the two arrive in either order across batches.
        """
        wanted = sorted(
            {
                (event.lineage.session_id, event.lineage.parent_tool_use_id)
                for _, event in items
                if event.lineage.parent_tool_use_id is not None
            }
        )
        agent_of_call: dict[tuple[str, str], str | None] = {}
        if wanted:
            found = await db.execute(
                _SELECT_PARENT_CALLS_BATCH,
                [session for session, _ in wanted],
                [call for _, call in wanted],
            )
            agent_of_call = {
                (row["session_id"], row["tool_use_id"]): row["agent_id"]
                for row in found
            }

        derived = []
        for topic, event in items:
            parent_tool_use_id = event.lineage.parent_tool_use_id
            known: tuple[ModelKnownParentToolCall, ...] = ()
            if (
                parent_tool_use_id is not None
                and (event.lineage.session_id, parent_tool_use_id) in agent_of_call
            ):
                known = (
                    ModelKnownParentToolCall(
                        session_id=event.lineage.session_id,
                        tool_use_id=parent_tool_use_id,
                        agent_id=agent_of_call[
                            (event.lineage.session_id, parent_tool_use_id)
                        ],
                    ),
                )
            derived.append(
                self._derive.handle(
                    ModelClaudeHookProjectionRequest(
                        event=event,
                        known_parent_calls=known,
                        source_topic=topic or None,
                    )
                )
            )

        # One row per event_id: ON CONFLICT cannot touch a row twice. A copy
        # that carries the producer sequence wins over one that lacks it.
        documents: dict[str, dict[str, Any]] = {}
        for result in derived:
            document = _event_document(result.event_row)
            held = documents.get(document["event_id"])
            if held is None or (
                (held["producer_seq"] is None and document["producer_seq"] is not None)
                or (held["actor"] is None and document["actor"] is not None)
            ):
                documents[document["event_id"]] = document
        inserted = await db.execute(
            _INSERT_EVENTS_BATCH, json.dumps(list(documents.values()))
        )
        landed = {
            str(row["event_id"]): bool(row.get("event_inserted", True))
            for row in inserted
        }

        spans: dict[tuple[str, str], dict[str, Any]] = {}
        for result in derived:
            if result.span_update is None:
                continue
            document = _span_document(result.span_update)
            key = (document["session_id"], document["agent_id"])
            spans[key] = (
                _merge_spans(spans[key], document) if key in spans else document
            )
        span_rows: dict[tuple[str, str], dict[str, Any]] = {}
        if spans:
            returned = await db.execute(
                _UPSERT_SPANS_BATCH, json.dumps(list(spans.values()))
            )
            span_rows = {
                (row["session_id"], row["agent_id"]): dict(row) for row in returned
            }

        repairs: dict[tuple[str, str], tuple[Any, ...]] = {}
        for result in derived:
            if result.resolves_children is not None:
                params = _repair_params(result.resolves_children)
                repairs[(params[0], params[1])] = params
        repaired: dict[tuple[str, str], int] = {}
        repaired_rows: dict[tuple[str, str], int] = {}
        for key, params in repairs.items():
            repaired_spans = await db.execute(_REPAIR_CHILD_SPANS, *params)
            repaired_events = await db.execute(_REPAIR_CHILD_EVENTS, *params[:3])
            repaired[key] = len(repaired_spans)
            repaired_rows[key] = len(repaired_spans) + len(repaired_events)

        outcomes: list[dict[str, Any]] = []
        written: set[str] = set()
        repair_owned: set[tuple[str, str]] = set()
        for result in derived:
            row = result.event_row
            event_id = str(row.event_id)
            first_copy = event_id not in written
            written.add(event_id)
            event_rows = 1 if first_copy and event_id in landed else 0
            rows_upserted = event_rows
            span_row: dict[str, Any] | None = None
            if result.span_update is not None:
                span_row = span_rows.get(
                    (result.span_update.session_id, result.span_update.agent_id)
                )
                rows_upserted += 1 if span_row is not None else 0
            repaired_count = 0
            if result.resolves_children is not None:
                params = _repair_params(result.resolves_children)
                repair_key = (params[0], params[1])
                if repair_key not in repair_owned:
                    repair_owned.add(repair_key)
                    repaired_count = repaired[repair_key]
                    rows_upserted += repaired_rows[repair_key]
            outcome: dict[str, Any] = {
                "rows_upserted": rows_upserted,
                "event_inserted": bool(first_copy and landed.get(event_id, False)),
                "event_id": event_id,
                "session_id": row.session_id,
                "agent_id": row.agent_id,
                "hook_event_name": row.hook_event_name.value,
                "parent_resolution": (
                    span_row["parent_resolution"] if span_row is not None else None
                ),
                "repaired_child_spans": repaired_count,
            }
            if rows_upserted == 0:
                # A redelivery of an event whose row is already stored, with
                # nothing of its own to add: the writer read the table and found
                # nothing owed, which is the designed outcome of a rebalance
                # replaying the log. It is not a lost write.
                outcome[NOOP_REASON_KEY] = EnumProjectionNoopReason.SKIPPED.value
            outcomes.append(outcome)
        return outcomes


__all__ = ["ClaudeHookEventsProjectionWriter"]
