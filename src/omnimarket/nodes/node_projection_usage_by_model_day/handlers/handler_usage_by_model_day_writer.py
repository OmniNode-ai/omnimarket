# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Transactional Postgres writer for bus-backed daily model usage."""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import yaml

from omnimarket.models.model_projection_request import ModelProjectionRequest
from omnimarket.nodes.node_projection_usage_by_model_day.handlers.handler_projection_usage_by_model_day import (
    HandlerProjectionUsageByModelDay,
)
from omnimarket.nodes.node_projection_usage_by_model_day.models import (
    ModelUsageCallDelta,
    ModelUsageCallEvent,
)
from omnimarket.projection.discovery import load_projection_exposures_from_contract
from omnimarket.projection.envelope import strip_runner_injected_keys
from omnimarket.projection.models import ProjectionTableConfig
from omnimarket.projection.runner import (
    BaseProjectionRunner,
    MessageMeta,
)
from omnimarket.projection.tenant_isolation import TENANT_GUC

logger = logging.getLogger(__name__)

# OMN-26056: SQLSTATE insufficient_privilege, matched by code so this module needs no driver import.
_INSUFFICIENT_PRIVILEGE = "42501"

# Read on the refused connection itself. The tables are found by OID, so a table that is absent
# gives no row (logged as unknown) instead of an error that would hide the refusal.
_REFUSED_IDENTITY = """
    SELECT current_user AS role_name, current_database() AS database_name, t.name AS table_name,
           has_table_privilege(c.oid, 'SELECT') AS can_select,
           has_table_privilege(c.oid, 'INSERT') AS can_insert,
           has_table_privilege(c.oid, 'UPDATE') AS can_update
    FROM (VALUES ('usage_by_model_day_calls'), ('usage_by_model_day')) AS t(name)
    LEFT JOIN pg_catalog.pg_class AS c
      ON c.relname = t.name
     AND c.relnamespace = (SELECT oid FROM pg_catalog.pg_namespace WHERE nspname = 'public')
    ORDER BY t.name DESC
"""

_INSERT_CALL = """
    INSERT INTO public.usage_by_model_day_calls (
        call_id, tenant_id, usage_day, model_id, input_tokens, output_tokens,
        cost_usd, occurred_at, cost_tier_name, usage_source
    ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10)
    ON CONFLICT (call_id) DO NOTHING
    RETURNING call_id
"""

# OMN-25861: migration 0004's columns, each once it is in force. 0004 is authored here and
# vendored into omnibase_infra after this code merges, so a lane's database can be a step
# behind the writer; like the key below, the writer follows the columns in force and
# writes as before until they are there. 0004's two ALTER TABLE statements can commit
# separately (the forward runner wraps a file in no transaction), so each column is read
# on its own: the call's backend is stored as soon as its column exists, and the row's
# backends counted once the day table's column exists too. A column is never dropped, so
# once in force it stays. Each table is locked before its column is read (_HOLD_CALLS
# here, _HOLD_AGGREGATE_KEY below): ROW EXCLUSIVE conflicts with the ACCESS EXCLUSIVE lock
# an ALTER TABLE takes, so the ALTER either committed before the read, and is seen, or
# waits for this write to commit.
_HOLD_CALLS = "LOCK TABLE public.usage_by_model_day_calls IN ROW EXCLUSIVE MODE"

_CALLS_BACKEND_IN_FORCE = """
    SELECT EXISTS (
        SELECT 1 FROM pg_attribute
        WHERE attrelid = 'public.usage_by_model_day_calls'::regclass
          AND attname = 'backend' AND NOT attisdropped
    )
"""

_DAY_BACKENDS_IN_FORCE = """
    SELECT EXISTS (
        SELECT 1 FROM pg_attribute
        WHERE attrelid = 'public.usage_by_model_day'::regclass
          AND attname = 'backends' AND NOT attisdropped
    )
"""

_INSERT_CALL_WITH_BACKEND = """
    INSERT INTO public.usage_by_model_day_calls (
        call_id, tenant_id, usage_day, model_id, input_tokens, output_tokens,
        cost_usd, occurred_at, cost_tier_name, usage_source, backend
    ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
    ON CONFLICT (call_id) DO NOTHING
    RETURNING call_id
"""

# A row's backends (OMN-25861 D1, the rule of delegation_model_routing_view_v4.sql): the
# sorted distinct backends its calls were reached through, where the backend is set and
# differs from the model, so a direct call adds nothing and a row of direct calls serves
# []. A call that stated no backend (NULL) is unknown, so its row serves NULL rather than
# a list that reads as complete (JG-19). Sorted by code point (COLLATE "C"), the order the
# local store's Python sort gives, so both stores serve one order whatever the database's
# collation.
_BACKENDS_OF_CALLS = """
           CASE WHEN bool_or(backend IS NULL) THEN NULL
                ELSE COALESCE(
                    jsonb_agg(DISTINCT backend COLLATE "C" ORDER BY backend COLLATE "C")
                        FILTER (WHERE backend <> '' AND backend <> model_id),
                    '[]'::jsonb
                )
           END"""

# OMN-21015 (Jonah, 2026-10-15 20:23Z): the writer follows the key in force. Migration
# 0003 keeps the three-column primary key and adds the four-column unique index the
# contract migration (OMN-21161) makes the key. True once the tier is in the key.
_TIER_KEY_IN_FORCE = """
    SELECT EXISTS (
        SELECT 1
        FROM pg_constraint AS c
        JOIN pg_attribute AS a ON a.attrelid = c.conrelid AND a.attnum = ANY (c.conkey)
        WHERE c.conrelid = 'public.usage_by_model_day'::regclass
          AND c.contype = 'p'
          AND a.attname = 'cost_tier_name'
    )
"""

# Taken before the key check. The contract migration's ALTER TABLE needs ACCESS
# EXCLUSIVE, so it waits for this write to commit, and the key the check reads stays
# the key until the recount is done; a migration that already committed is seen.
_HOLD_AGGREGATE_KEY = "LOCK TABLE public.usage_by_model_day IN ROW EXCLUSIVE MODE"

# While the three-column key is the key: one row per model and day under
# not_tier_routed, recounted from all its calls, as the writer before 0003 did. A
# four-column target here would meet the three-column key on a second tier and raise
# a unique violation the runner re-reads forever. Each call row keeps its real tier.
_RECOUNT_MODEL_DAY_UNDER_OLD_KEY = """
    INSERT INTO public.usage_by_model_day (
        tenant_id, usage_day, model_id, input_tokens, output_tokens,
        cost_usd, measured_cost_usd, unmeasured_call_count, call_count, updated_at
    )
    SELECT tenant_id, usage_day, model_id, SUM(input_tokens), SUM(output_tokens),
           SUM(cost_usd),
           SUM(cost_usd) FILTER (WHERE usage_source = 'measured'),
           COUNT(*) FILTER (WHERE usage_source <> 'measured'),
           COUNT(*), clock_timestamp()
    FROM public.usage_by_model_day_calls
    WHERE tenant_id = $1 AND usage_day = $2 AND model_id = $3
    GROUP BY tenant_id, usage_day, model_id
    ON CONFLICT (tenant_id, usage_day, model_id) DO UPDATE SET
        input_tokens = EXCLUDED.input_tokens,
        output_tokens = EXCLUDED.output_tokens,
        cost_usd = EXCLUDED.cost_usd,
        measured_cost_usd = EXCLUDED.measured_cost_usd,
        unmeasured_call_count = EXCLUDED.unmeasured_call_count,
        call_count = EXCLUDED.call_count,
        updated_at = EXCLUDED.updated_at,
        projection_cursor = EXCLUDED.projection_cursor
"""

# Once the tier is in the key: every tier of the model's day, recounted from its
# calls. All of them, not only the new call's, so the first call after the switch
# also splits the day the interim row folded together.
# measured_cost_usd sums the measured calls only, and is NULL (not 0) when the key
# has none; unmeasured_call_count counts the rest. cost_usd and call_count keep
# their meaning: every call.
_RECOUNT_AGGREGATE = """
    INSERT INTO public.usage_by_model_day (
        tenant_id, usage_day, model_id, cost_tier_name, input_tokens,
        output_tokens, cost_usd, measured_cost_usd, unmeasured_call_count,
        call_count, updated_at
    )
    SELECT tenant_id, usage_day, model_id, cost_tier_name, SUM(input_tokens),
           SUM(output_tokens),
           SUM(cost_usd),
           SUM(cost_usd) FILTER (WHERE usage_source = 'measured'),
           COUNT(*) FILTER (WHERE usage_source <> 'measured'),
           COUNT(*), clock_timestamp()
    FROM public.usage_by_model_day_calls
    WHERE tenant_id = $1 AND usage_day = $2 AND model_id = $3
    GROUP BY tenant_id, usage_day, model_id, cost_tier_name
    ON CONFLICT (tenant_id, usage_day, model_id, cost_tier_name) DO UPDATE SET
        input_tokens = EXCLUDED.input_tokens,
        output_tokens = EXCLUDED.output_tokens,
        cost_usd = EXCLUDED.cost_usd,
        measured_cost_usd = EXCLUDED.measured_cost_usd,
        unmeasured_call_count = EXCLUDED.unmeasured_call_count,
        call_count = EXCLUDED.call_count,
        updated_at = EXCLUDED.updated_at,
        projection_cursor = EXCLUDED.projection_cursor
"""

# Once the tier is in the key, a row of the model's day whose tier no call stands
# under is the folded not_tier_routed row from before the switch: remove it, or the
# day counts those calls twice. 0003 grants the writer DELETE for this.
_DROP_TIERS_WITHOUT_CALLS = """
    DELETE FROM public.usage_by_model_day AS agg
    WHERE agg.tenant_id = $1 AND agg.usage_day = $2 AND agg.model_id = $3
      AND NOT EXISTS (
          SELECT 1 FROM public.usage_by_model_day_calls AS calls
          WHERE calls.tenant_id = agg.tenant_id AND calls.usage_day = agg.usage_day
            AND calls.model_id = agg.model_id
            AND calls.cost_tier_name = agg.cost_tier_name
      )
    RETURNING agg.tenant_id, agg.usage_day, agg.model_id, agg.cost_tier_name
"""

# OMN-21015: each row's share of its tenant's calls that day. A new call changes
# every share of the day, so every row of it is rewritten, its cursor re-stamped
# from the column's own sequence (granted to the writer by migration 0001), and
# every one is returned to be republished.
_RESHARE_DAY = """
    UPDATE public.usage_by_model_day AS agg
    SET call_share = agg.call_count::double precision / day.calls,
        updated_at = clock_timestamp(),
        projection_cursor = nextval('public.usage_by_model_day_projection_cursor_seq')
    FROM (
        SELECT SUM(call_count) AS calls
        FROM public.usage_by_model_day
        WHERE tenant_id = $1 AND usage_day = $2
    ) AS day
    WHERE agg.tenant_id = $1 AND agg.usage_day = $2 AND day.calls > 0
    RETURNING agg.tenant_id, agg.usage_day, agg.model_id, agg.cost_tier_name,
              agg.input_tokens, agg.output_tokens, agg.cost_usd,
              agg.measured_cost_usd, agg.unmeasured_call_count, agg.call_count,
              agg.call_share, agg.updated_at, agg.projection_cursor
"""


def _replace_once(statement: str, edits: tuple[tuple[str, str], ...]) -> str:
    """``statement`` with each anchor replaced, refusing an anchor that is not there exactly once."""
    for anchor, replacement in edits:
        if statement.count(anchor) != 1:
            raise RuntimeError(f"writer statement anchor not found once: {anchor!r}")
        statement = statement.replace(anchor, replacement)
    return statement


def _counting_backends(recount: str) -> str:
    """A recount that also writes the row's backends, for a database with 0004 in force."""
    return _replace_once(
        recount,
        (
            (
                "call_count, updated_at\n    )",
                "call_count, updated_at, backends\n    )",
            ),
            (
                "COUNT(*), clock_timestamp()",
                "COUNT(*), clock_timestamp()," + _BACKENDS_OF_CALLS,
            ),
            (
                "projection_cursor = EXCLUDED.projection_cursor",
                "projection_cursor = EXCLUDED.projection_cursor,\n"
                "        backends = EXCLUDED.backends",
            ),
        ),
    )


# The same statements once 0004 is in force: each recount also writes the row's
# backends, and the day's rows are returned with them for the bus snapshot.
_RECOUNT_MODEL_DAY_UNDER_OLD_KEY_WITH_BACKENDS = _counting_backends(
    _RECOUNT_MODEL_DAY_UNDER_OLD_KEY
)
_RECOUNT_AGGREGATE_WITH_BACKENDS = _counting_backends(_RECOUNT_AGGREGATE)
_RESHARE_DAY_WITH_BACKENDS = _replace_once(
    _RESHARE_DAY,
    (
        (
            "agg.call_share, agg.updated_at, agg.projection_cursor",
            "agg.call_share, agg.updated_at, agg.projection_cursor, agg.backends",
        ),
    ),
)


def _wire_row(row: dict[str, Any]) -> dict[str, Any]:
    # asyncpg returns JSONB as its text; backends (OMN-25861) is decoded so the row this
    # writer returns carries the list the exposure serves, not its JSON text.
    return {
        key: value.isoformat()
        if isinstance(value, date | datetime)
        else str(value)
        if isinstance(value, Decimal)
        else json.loads(value)
        if key == "backends" and isinstance(value, str)
        else value
        for key, value in row.items()
    }


@dataclass(frozen=True)
class UsageCallWrite:
    """One stored call's effect: every row of the tenant's day with its share, and the rows the switch removed."""

    rows: list[Any]
    removed: list[Any]


async def write_usage_call(
    conn: Any, delta: ModelUsageCallDelta, *, schema: str = "public"
) -> UsageCallWrite | None:
    """Store one call and recount its model's day on ``conn``, inside the caller's transaction.

    Follows the key in force (migration 0003, OMN-21161): under the three-column key the model's day is one row under
    not_tier_routed; under the four-column key it is one row per tier. Returns ``None`` when the call was already
    stored. ``schema`` is for tests on a throwaway schema; the writer always uses ``public``.
    """

    def sql(statement: str) -> str:
        return (
            statement
            if schema == "public"
            else statement.replace("public.", f"{schema}.")
        )

    usage_day = date.fromisoformat(delta.usage_day)
    call = (
        delta.call_id,
        delta.tenant_id,
        usage_day,
        delta.model_id,
        delta.input_tokens,
        delta.output_tokens,
        delta.cost_usd,
        delta.occurred_at,
        delta.cost_tier_name,
        delta.usage_source.value,
    )
    # OMN-25861: each of 0004's columns is written only once it exists (_CALLS_BACKEND_IN_FORCE).
    await conn.execute(sql(_HOLD_CALLS))
    if await conn.fetchval(sql(_CALLS_BACKEND_IN_FORCE)):
        inserted = await conn.fetch(
            sql(_INSERT_CALL_WITH_BACKEND), *call, delta.backend
        )
    else:
        inserted = await conn.fetch(sql(_INSERT_CALL), *call)
    if not inserted:
        return None
    key = (delta.tenant_id, usage_day, delta.model_id)
    removed: list[Any] = []
    await conn.execute(sql(_HOLD_AGGREGATE_KEY))
    # A row's backends are counted only when the day table has the column and the calls
    # table has the backends to count; 0004 adds the calls column first.
    backends = bool(await conn.fetchval(sql(_DAY_BACKENDS_IN_FORCE))) and bool(
        await conn.fetchval(sql(_CALLS_BACKEND_IN_FORCE))
    )
    if await conn.fetchval(sql(_TIER_KEY_IN_FORCE)):
        recount = _RECOUNT_AGGREGATE_WITH_BACKENDS if backends else _RECOUNT_AGGREGATE
        await conn.execute(sql(recount), *key)
        removed = list(await conn.fetch(sql(_DROP_TIERS_WITHOUT_CALLS), *key))
    else:
        recount = (
            _RECOUNT_MODEL_DAY_UNDER_OLD_KEY_WITH_BACKENDS
            if backends
            else _RECOUNT_MODEL_DAY_UNDER_OLD_KEY
        )
        await conn.execute(sql(recount), *key)
    reshare = _RESHARE_DAY_WITH_BACKENDS if backends else _RESHARE_DAY
    rows = list(await conn.fetch(sql(reshare), delta.tenant_id, usage_day))
    return UsageCallWrite(rows=rows, removed=removed)


async def _log_refused_identity(conn: Any) -> None:
    """Log who the refused connection is and what it holds on the two tables, never how it connected.

    Never raises: the refusal being handled must reach the runtime unchanged.
    """
    try:
        rows = await conn.fetch(_REFUSED_IDENTITY)
        privileges = "; ".join(
            f"has_table_privilege(public.{row['table_name']}): "
            + " ".join(
                f"{name}={'unknown' if row[column] is None else row[column]}"
                for name, column in (
                    ("SELECT", "can_select"),
                    ("INSERT", "can_insert"),
                    ("UPDATE", "can_update"),
                )
            )
            for row in rows
        )
        logger.error(
            "usage writer refused for privilege: current_user=%s current_database=%s; %s",
            rows[0]["role_name"],
            rows[0]["database_name"],
            privileges,
        )
    except Exception as exc:
        logger.error(
            "usage writer refused for privilege; its identity could not be read (%s)",
            type(exc).__name__,
        )


class UsageByModelDayProjectionWriter(BaseProjectionRunner):
    """Deduplicate calls, recount their key atomically, and publish accepted rows."""

    onex_runtime_inprocess_dispatch = True

    def __init__(self, contract_path: Path | None = None) -> None:
        super().__init__()
        path = contract_path or Path(__file__).parent.parent / "contract.yaml"
        with open(path) as handle:
            self._contract: dict[str, Any] = yaml.safe_load(handle)
        exposures = load_projection_exposures_from_contract(
            self._contract, str(self._contract["name"]), path
        )
        self._snapshot_exposure: ProjectionTableConfig | None = next(
            (exposure for exposure in exposures if exposure.bus_backed), None
        )
        self._derive = HandlerProjectionUsageByModelDay()

    @property
    def subscribe_topics(self) -> list[str]:
        return list(self._contract.get("event_bus", {}).get("subscribe_topics", []))

    @property
    def topics(self) -> list[str]:
        return self.subscribe_topics

    @property
    def poison_dlq_topics(self) -> list[str]:
        return list(self._contract.get("event_bus", {}).get("dlq_topics", []))

    async def publish_dlq(self, topic: str, value: bytes) -> None:
        publish = await self.get_publish_fn()
        if publish is None:
            raise RuntimeError(f"no DLQ publisher configured for {topic}")
        await publish(topic, value)

    def project_request(self, request: ModelProjectionRequest) -> dict[str, Any]:
        topics = self.subscribe_topics
        data = dict(request.payload)
        topic = request.topic_or(topics[0] if topics else "")
        meta = request.message_meta(topic)
        return asyncio.run(self._project_one_message(topic, data, meta))

    async def _project_one_message(
        self, topic: str, data: dict[str, Any], meta: MessageMeta
    ) -> dict[str, Any]:
        await self.db.connect()
        try:
            row = await self._project_call(data, meta)
        finally:
            await self._stop_producer()
            await self.db.close()
        return {"rows_upserted": int(row is not None), "aggregate_row": row}

    async def project_event(
        self, topic: str, data: dict[str, Any], meta: MessageMeta
    ) -> bool:
        await self._project_call(data, meta)
        return True

    async def _project_call(
        self, data: dict[str, Any], meta: MessageMeta
    ) -> dict[str, Any] | None:
        payload = strip_runner_injected_keys(data)
        payload.pop("_db", None)
        # ValidationError must reach the runtime's POISON/DLQ classifier.
        delta = self._derive.handle(ModelUsageCallEvent.model_validate(payload))
        # execute() acquires a new connection/transaction for each statement.
        # Keep the insert, recount and shares on ONE connection instead. Lock
        # the tenant's day before inserting: every share of the day moves with
        # each call, so two calls of one day must not share-out stale counts.
        async with self.db.pool.acquire() as conn:
            try:
                async with conn.transaction():
                    await conn.execute(
                        "SELECT set_config($1, $2, true)", TENANT_GUC, delta.tenant_id
                    )
                    await conn.execute(
                        "SELECT pg_advisory_xact_lock(hashtextextended($1, 0))",
                        json.dumps(
                            [
                                "usage_by_model_day",
                                delta.tenant_id,
                                delta.usage_day,
                            ]
                        ),
                    )
                    written = await write_usage_call(conn, delta)
                    if written is None:
                        return None
                    day = [_wire_row(dict(r)) for r in written.rows]
                    removed = [_wire_row(dict(r)) for r in written.removed]
            except Exception as exc:
                # The transaction has rolled back, so the connection answers again.
                if getattr(exc, "sqlstate", None) == _INSUFFICIENT_PRIVILEGE:
                    await _log_refused_identity(conn)
                raise
        if self._snapshot_exposure is not None:
            for removed_key in removed:
                await self.publish_snapshot_delta(
                    self._snapshot_exposure,
                    op="delete",
                    row=None,
                    key=removed_key,
                    source_event_id=delta.call_id,
                    source_topic=meta.topic,
                    source_partition=meta.partition,
                    source_offset=meta.offset,
                    tenant_id=delta.tenant_id,
                )
            for day_row in day:
                await self.publish_snapshot_delta(
                    self._snapshot_exposure,
                    op="upsert",
                    row=day_row,
                    source_event_id=delta.call_id,
                    source_topic=meta.topic,
                    source_partition=meta.partition,
                    source_offset=meta.offset,
                    tenant_id=delta.tenant_id,
                )
        # Under the three-column key the model's day is one row under not_tier_routed,
        # whatever the call's tier; under the tier key it is the call's own tier's row.
        mine = [r for r in day if r["model_id"] == delta.model_id]
        return next(
            (r for r in mine if r["cost_tier_name"] == delta.cost_tier_name), mine[0]
        )


__all__ = ["UsageByModelDayProjectionWriter", "UsageCallWrite", "write_usage_call"]
