# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""NodeDatabaseSweep — Projection table health and migration tracking.

Scans all tables in omnidash_analytics for row count and staleness,
and checks migration state for each ONEX database (Alembic + Drizzle).

ONEX node type: COMPUTE — deterministic scan, no LLM calls.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
import os
import subprocess
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, overload
from uuid import UUID

from omnibase_infra.runtime.models.model_runtime_tick import ModelRuntimeTick
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from omnimarket.handlers.declared_row_count import (
    DeclaredRowCountError,
    count_sweep_claim_rows,
)
from omnimarket.handlers.declared_setting import declared_setting
from omnimarket.handlers.declared_table_sizes import (
    UNBOUND_ALARM,
    ModelDatabaseSizes,
    SizeConnect,
    _declaration,
    read_declared_table_sizes,
    table_size_interval_seconds,
)
from omnimarket.handlers.delivery_cache import load_contract
from omnimarket.handlers.lab_database_psql import (
    lab_database_psql_argv,
    lab_database_psql_env,
)
from omnimarket.handlers.overlay_store import customer_path_settings
from omnimarket.projection.postgres_read_database import (
    connect_read_only,
    read_sql_composer,
)
from omnimarket.projection.relation_domains import (
    NODES_DIR,
    iter_contract_relation_declarations,
)
from omnimarket.projection.runner import ModelProjectionRuntimeBinding

# Injectable probe seam (OMN-13676). The database sweep collects every signal it
# classifies by shelling ``psql`` against live projection databases. To make the
# pure classification logic deterministically testable without a live DB — and
# without monkeypatching ``subprocess`` — the psql boundary is a constructor-
# injected collaborator: a callable ``(query, database) -> (returncode, stdout,
# stderr)``. Production wiring leaves it ``None`` and the module default ``_psql``
# (real subprocess) is used; tests inject a fake that returns synthetic rows.
PsqlRunner = Callable[[str, str], tuple[int, str, str]]

_log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------

_ALEMBIC_REPOS = [
    ("omnibase_infra", "omnibase_infra", "src/omnibase_infra/migrations/versions"),
    (
        "omniintelligence",
        "omniintelligence",
        "src/omniintelligence/migrations/versions",
    ),
    ("omnimemory", "omnimemory_db", "src/omnimemory/migrations/versions"),
]
_DRIZZLE_REPOS = [
    ("omnidash", "omnidash_analytics", "migrations"),
]

# Node-owned (vendored) migrations live under omnimarket's own source tree at
# src/omnimarket/nodes/<node>/migrations/*.sql (OMN-12559). The
# omnibase_infra forward-migration runner mirrors these and applies each under a
# namespaced id  node:<node>:<filename>  in public.schema_migrations of the node
# projection database. The repo, projection database, and namespaced id space
# are fixed by that runner contract; this sweep is the detection path for a file
# that was vendored but never applied (OMN-13636 — WS-F Phase 4 application gap).
_NODE_MIGRATION_REPO = "omnimarket"
_NODE_MIGRATION_DB = "omnidash_analytics"
_NODE_MIGRATION_GLOB = "src/omnimarket/nodes/*/migrations/*.sql"
_NODE_MIGRATION_ID_PREFIX = "node:"

_TIMESTAMP_COLUMNS = (
    "created_at",
    "timestamp",
    "emitted_at",
    "updated_at",
    "recorded_at",
)


class ModelTableHealthResult(BaseModel):
    """Health classification for a single projection table."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    table_name: str
    row_count: int = 0
    latest_row: str | None = None  # ISO timestamp string or None
    status: str  # HEALTHY | STALE | EMPTY | MISSING | ORPHAN | NO_TIMESTAMP
    drizzle_defined: bool = False
    message: str = ""


class ModelMigrationStateResult(BaseModel):
    """Migration state for a single database."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    database: str
    repo: str
    migration_tool: str  # alembic | drizzle | node-vendored
    disk_migrations: int = 0
    applied_migrations: int = 0
    current_head: str | None = None
    status: str  # CURRENT | PENDING | AHEAD | FAILED | NO_TABLE | ERROR
    message: str = ""


class ModelClaimRow(BaseModel):
    """One row of the claim table: its key, kind, time and answer flag."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    delivery_id: str
    row_kind: str
    claimed_at: str | None
    final_answer_held: bool | None  # None: this kind of row holds no answer


class ModelLedgerRecord(BaseModel):
    """One event ledger record: its position, times and envelope id."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    topic: str
    partition: int
    offset: int
    event_time: str | None
    written_at: str
    envelope_id: str | None


class ModelRecordKeyReading(BaseModel):
    """One declared record key's state — booleans and a count, never a row value."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_name: str
    table_name: str
    index_name: str
    second_key_column: str
    key_present: bool = False
    key_valid: bool = False
    rows_with_empty_second_key: int | None = None


class ModelRecordKeysRead(BaseModel):
    """The declared record keys of one database, or why they were not read."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    database: str
    keys: list[ModelRecordKeyReading] = Field(default_factory=list)
    alarm: str = ""
    error: str = ""


# ---------------------------------------------------------------------------
# Declared database size limits (OMN-28763)
# ---------------------------------------------------------------------------

# The limit, the alert mark and the days kept are one record of the settings
# store, named by the contract's ``size_limit_overlay_id``. No number is written
# here, so a record that is absent, unread or invalid is its own alarm.

# Answers the settings store's document of one overlay id, or None for no record.
LimitRecordRead = Callable[[str], object]

OVER_LIMIT_ALARM = "database-size-over-limit"
OVER_ALERT_ALARM = "database-size-over-alert"
LIMIT_UNREAD_ALARM = "database-size-limit-unread"


class ModelDatabaseSizeLimit(BaseModel):
    """The settings record that judges one database's size."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: str = "1.0.0"
    limit_bytes: int = Field(gt=0)
    alert_bytes: int = Field(gt=0)
    keep_days: int = Field(gt=0)

    @model_validator(mode="after")
    def _alert_comes_first(self) -> ModelDatabaseSizeLimit:
        if self.alert_bytes > self.limit_bytes:
            raise ValueError("alert_bytes is above limit_bytes")
        return self


class ModelDatabaseSizeJudgement(BaseModel):
    """One database's size beside the record that judges it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    database: str
    # Tables, indexes and overflow of every table; None when they were not read.
    database_bytes: int | None = None
    size_limit: ModelDatabaseSizeLimit | None = None
    size_alarm: str = ""


class DatabaseSweepRequest(BaseModel):
    """Input for the database sweep handler."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    omni_home: str = Field(default="")
    table: str | None = None
    staleness_threshold_hours: int = 24
    staleness_thresholds: dict[str, float] | None = (
        None  # table_name → hours; overrides global
    )
    dry_run: bool = False
    # Set means the run answers only the claim row count for that delivery id.
    claim_delivery_id: UUID | None = None
    # Set means the run answers only the claim rows and ledger records for that run.
    claim_correlation_id: UUID | None = None
    # Set means the run answers only the table sizes of the declared databases.
    table_sizes: bool = False
    # Set means the run answers only the state of the declared record keys.
    record_keys: bool = False


class DatabaseSweepResult(BaseModel):
    """Output of the database sweep handler."""

    model_config = ConfigDict(extra="forbid")

    table_results: list[ModelTableHealthResult] = Field(default_factory=list)
    migration_results: list[ModelMigrationStateResult] = Field(default_factory=list)
    tables_healthy: int = 0
    tables_stale: int = 0
    tables_empty: int = 0
    tables_missing: int = 0
    tables_orphan: int = 0
    tables_unknown: int = 0
    migrations_current: int = 0
    migrations_pending: int = 0
    migrations_failed: int = 0
    status: str = "healthy"  # healthy | issues_found | error
    dry_run: bool = False
    # OMN-14526: non-empty when the table scan could not be completed. A failed
    # scan must never be reported as ``tables_empty=0`` — that is indistinguishable
    # from a clean scan and is how five empty ledger tables stayed invisible.
    table_scan_error: str = ""
    claim_row_count: int | None = None
    claim_read_error: str = ""
    claim_rows: list[ModelClaimRow] | None = None
    ledger_records: list[ModelLedgerRecord] | None = None
    ledger_read_error: str = ""
    table_size_results: list[ModelDatabaseSizes] = Field(default_factory=list)
    record_key_results: ModelRecordKeysRead | None = None
    size_limit_results: list[ModelDatabaseSizeJudgement] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Declared record keys (OMN-28340)
# ---------------------------------------------------------------------------

_RECORD_KEY_CONTRACT = NODES_DIR / "node_database_sweep" / "contract.yaml"

# A declared record key is a unique index: present means pg_index holds it for
# the declared table, valid means its indisvalid flag is set.
_INDEX_STATE_SQL = (
    "SELECT i.indisvalid FROM pg_index i "
    "WHERE i.indexrelid = to_regclass(%s) "
    "AND i.indrelid = to_regclass(%s) AND i.indisunique"
)

# The second key column's nullability and type decide which empty rows can
# exist at all; nothing of a row value is selected.
_COLUMN_STATE_SQL = (
    "SELECT a.attnotnull, a.atttypid = 'text'::regtype FROM pg_attribute a "
    "WHERE a.attrelid = to_regclass(%s) AND a.attname = %s AND NOT a.attisdropped"
)

_COUNT_TEXT_EMPTY_SQL = "SELECT count(*) FROM {} WHERE {} IS NULL OR {} = ''"
_COUNT_NULLABLE_SQL = "SELECT count(*) FROM {} WHERE {} IS NULL"


def _stored_limit_record(overlay_id: str) -> object:
    store = customer_path_settings.declared_store_from_inputs(overlay_id)
    if store is None:
        return None
    return customer_path_settings.document_from_store(store, overlay_id)


def _read_size_limit(
    overlay_id: str, limit_record: LimitRecordRead
) -> ModelDatabaseSizeLimit | None:
    try:
        record = limit_record(overlay_id)
        if record is None:
            _log.error("%s holds no record in the settings store", overlay_id)
            return None
        return ModelDatabaseSizeLimit.model_validate(record)
    except ValidationError as exc:
        fields = sorted({".".join(str(p) for p in e["loc"]) for e in exc.errors()})
        _log.error("the record %s is invalid: fields %s", overlay_id, fields)
    except Exception as exc:  # any store failure is one fact: the record is unread
        # The message can carry the store's address, so only the class leaves.
        _log.error("the record %s was not read: %s", overlay_id, type(exc).__name__)
    return None


def judge_declared_database_sizes(
    sizes: list[ModelDatabaseSizes],
    limit_record: LimitRecordRead | None = None,
    contract_path: Path = _RECORD_KEY_CONTRACT,
) -> list[ModelDatabaseSizeJudgement]:
    """Judge every database that names a limit record against that record."""
    read = {entry.database: entry for entry in sizes}
    judgements: list[ModelDatabaseSizeJudgement] = []
    for entry in _declaration(contract_path)["databases"]:
        if "size_limit_overlay_id" not in entry:
            continue
        name = str(entry["name"])
        found = read.get(name)
        size = (
            None
            if found is None or found.alarm or found.error
            else sum(table.total_bytes for table in found.tables)
        )
        limit = _read_size_limit(
            str(entry["size_limit_overlay_id"]), limit_record or _stored_limit_record
        )
        alarm = ""
        if limit is None:
            alarm = LIMIT_UNREAD_ALARM
        elif size is not None and size >= limit.limit_bytes:
            alarm = OVER_LIMIT_ALARM
        elif size is not None and size >= limit.alert_bytes:
            alarm = OVER_ALERT_ALARM
        if alarm:
            _log.error("ALARM %s: %s at %s bytes", alarm, name, size)
        judgements.append(
            ModelDatabaseSizeJudgement(
                database=name, database_bytes=size, size_limit=limit, size_alarm=alarm
            )
        )
    return judgements


def _quoted(identifier: str) -> str:
    """Quote a contract-declared identifier as PostgreSQL reads it."""
    escaped = identifier.replace('"', '""')
    return f'"{escaped}"'


def _read_one_record_key(cur: Any, entry: Mapping[str, Any]) -> ModelRecordKeyReading:
    """Answer one declared key's state with booleans and a count only."""
    schema = str(entry["schema"])
    table = str(entry["table"])
    index = str(entry["index"])
    column = str(entry["second_key_column"])
    relation = f"{schema}.{table}"

    cur.execute(_INDEX_STATE_SQL, (f"{schema}.{index}", relation))
    state = cur.fetchone()
    key_present = state is not None
    key_valid = bool(state[0]) if state is not None else False

    cur.execute(_COLUMN_STATE_SQL, (relation, column))
    column_state = cur.fetchone()
    rows_with_empty: int | None
    if column_state is None:
        # Table or column missing: the count is unknown, never zero.
        rows_with_empty = None
    else:
        not_null, is_text = bool(column_state[0]), bool(column_state[1])
        if is_text:
            query = _COUNT_TEXT_EMPTY_SQL.format(
                f"{_quoted(schema)}.{_quoted(table)}",
                _quoted(column),
                _quoted(column),
            )
            cur.execute(query)
            rows_with_empty = int(cur.fetchone()[0])
        elif not not_null:
            query = _COUNT_NULLABLE_SQL.format(
                f"{_quoted(schema)}.{_quoted(table)}",
                _quoted(column),
            )
            cur.execute(query)
            rows_with_empty = int(cur.fetchone()[0])
        else:
            # NOT NULL and not text: the database refuses an empty second key,
            # so the answer is 0 without scanning the table.
            rows_with_empty = 0

    return ModelRecordKeyReading(
        schema_name=schema,
        table_name=table,
        index_name=index,
        second_key_column=column,
        key_present=key_present,
        key_valid=key_valid,
        rows_with_empty_second_key=rows_with_empty,
    )


def read_declared_record_keys(
    contract_path: Path = _RECORD_KEY_CONTRACT,
    *,
    connect: SizeConnect | None = None,
) -> ModelRecordKeysRead:
    """Answer the state of the record keys the contract's ``record_key_read`` names.

    The same shape as ``read_declared_table_sizes``: a DSN secret ref resolved
    as the projection binding resolves it (an unbound, blank or templated one is
    a named alarm with no keys, never a healthy empty answer), a read-only session, and a
    driver error reduced to its class name and pgcode — the message can carry
    the address or row data, so it never leaves this function.
    """
    block = load_contract(contract_path)["record_key_read"]
    database = block["database"]
    name = str(database["name"])
    ref = str(database["database_url_secret_ref"])
    # Only the database reference of the binding is used: this read holds no consumer.
    binding = ModelProjectionRuntimeBinding.model_construct(
        kafka_bootstrap_servers="", database_url_secret_ref=ref
    )
    try:
        dsn = binding.resolve_database_url()
    except RuntimeError:
        dsn = ""
    if not dsn or dsn.startswith("$"):
        _log.error("ALARM %s: %s has no address (%s)", UNBOUND_ALARM, name, ref)
        return ModelRecordKeysRead(database=name, alarm=UNBOUND_ALARM)
    if connect is None:
        connect = connect_read_only
    conn: Any = None
    try:
        conn = connect(dsn)
        conn.set_session(readonly=True)
        with conn.cursor() as cur:
            keys = [_read_one_record_key(cur, entry) for entry in block.get("keys", [])]
    except Exception as exc:
        # The message can carry the address or row data, so only the class and
        # code leave.
        code = getattr(exc, "pgcode", None)
        error = type(exc).__name__ + (f" ({code})" if code else "")
        _log.error("record keys of %s not read: %s", name, error)
        return ModelRecordKeysRead(database=name, error=error)
    finally:
        if conn is not None:
            conn.close()
    return ModelRecordKeysRead(database=name, keys=keys)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _run(
    cmd: list[str], cwd: str | None = None, timeout: int = 15
) -> tuple[int, str, str]:
    """Run a subprocess and return (returncode, stdout, stderr)."""
    try:
        r = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            cwd=cwd,
            timeout=timeout,
            check=False,
        )
        return r.returncode, r.stdout.strip(), r.stderr.strip()
    except (subprocess.TimeoutExpired, OSError, FileNotFoundError) as exc:
        return -1, "", str(exc)


# ---------------------------------------------------------------------------
# Connection target
# ---------------------------------------------------------------------------
# OMN-13717: a bare local-socket ``psql -d <db>`` found no database and reported
# zero tables. The target is always the declared lab database (host, port, user).


def _build_psql_argv(query: str, database: str) -> list[str]:
    """Build the argv that runs ``query`` against ``database`` on the lab database."""
    return lab_database_psql_argv(database, ["-tAc", query])


def _psql(
    query: str, database: str, env: dict[str, str] | None = None
) -> tuple[int, str, str]:
    """Run a psql query on the lane projection DB; return (rc, stdout, stderr)."""
    pg_env = lab_database_psql_env()
    if env:
        pg_env.update(env)
    argv = _build_psql_argv(query, database)
    try:
        r = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            env=pg_env,
            timeout=30,
            check=False,
        )
        return r.returncode, r.stdout.strip(), r.stderr.strip()
    except (subprocess.TimeoutExpired, OSError, FileNotFoundError) as exc:
        return -1, "", str(exc)


def _get_drizzle_tables(omni_home: str) -> set[str]:
    """Extract table names defined in omnidash Drizzle schemas."""
    schema_dir = Path(omni_home) / "omnidash" / "shared"
    tables: set[str] = set()
    if not schema_dir.is_dir():
        return tables
    for ts_file in schema_dir.glob("*-schema.ts"):
        try:
            content = ts_file.read_text(encoding="utf-8", errors="replace")
            import re

            for m in re.finditer(r'pgTable\(\s*["\']([^"\']+)["\']', content):
                tables.add(m.group(1))
        except OSError:
            pass
    return tables


def _check_table(
    table: str,
    database: str,
    staleness_hours: int,
    drizzle_tables: set[str],
    staleness_thresholds: dict[str, float] | None = None,
    psql: PsqlRunner | None = None,
) -> ModelTableHealthResult:
    """Check a single table's health."""
    # Resolve the probe seam at call time so that patching the module ``_psql``
    # (existing golden-chain tests) keeps working when no runner is injected.
    psql = psql or _psql
    drizzle_defined = table in drizzle_tables

    # OMN-14526: EMPTINESS IS ORTHOGONAL TO FRESHNESS. This previously short-circuited
    # to UNKNOWN for any table absent from the Drizzle schema — WITHOUT EVER COUNTING
    # ROWS. The emitted ``row_count=0`` was the model default, not a measurement: a
    # zero that looks like evidence and is not. Because ``UNKNOWN`` is not an issue
    # state, every empty non-Drizzle table (e.g. pr_lifecycle_ledger_entries, 0 rows)
    # was invisible — the second half of why OMN-14525's empty ledgers went unseen.
    #
    # A row count is always obtainable, even with no timestamp column. Count first,
    # and let a genuine zero be EMPTY regardless of what freshness metadata exists.
    has_freshness_metadata = drizzle_defined or (
        staleness_thresholds is not None and table in staleness_thresholds
    )
    if not has_freshness_metadata:
        rc, out, err = psql(f"SELECT count(*) FROM {table};", database)
        if rc != 0:
            return ModelTableHealthResult(
                table_name=table,
                status="MISSING",
                drizzle_defined=False,
                message=f"row-count query error: {err[:200]}",
            )
        try:
            row_count = int(out.strip())
        except ValueError:
            return ModelTableHealthResult(
                table_name=table,
                status="MISSING",
                drizzle_defined=False,
                message=f"unexpected row-count output: {out[:80]!r}",
            )
        if row_count == 0:
            return ModelTableHealthResult(
                table_name=table,
                row_count=0,
                status="EMPTY",
                drizzle_defined=False,
                message="table has zero rows (no freshness metadata, but emptiness is knowable)",
            )
        return ModelTableHealthResult(
            table_name=table,
            row_count=row_count,
            status="UNKNOWN",
            drizzle_defined=False,
            message="populated, but staleness unassessable: not in Drizzle schema and no per-table threshold",
        )

    effective_hours: float = (
        staleness_thresholds[table]
        if staleness_thresholds and table in staleness_thresholds
        else staleness_hours
    )
    if effective_hours <= 0:
        return ModelTableHealthResult(
            table_name=table,
            status="UNKNOWN",
            drizzle_defined=drizzle_defined,
            message="invalid staleness threshold: expected hours > 0",
        )

    # Try each timestamp column in priority order
    for ts_col in _TIMESTAMP_COLUMNS:
        has_ts_col_rc, has_ts_col_out, _ = psql(
            f"SELECT 1 FROM information_schema.columns "
            f"WHERE table_name='{table}' AND column_name='{ts_col}' LIMIT 1;",
            database,
        )
        if has_ts_col_rc == 0 and has_ts_col_out:
            # This column exists — run full health query
            query = (
                f"SELECT count(*), max({ts_col})::text, "
                f"CASE "
                f"  WHEN count(*) = 0 THEN 'EMPTY' "
                f"  WHEN max({ts_col}) < now() - interval '{effective_hours} hours' THEN 'STALE' "
                f"  ELSE 'HEALTHY' "
                f"END "
                f"FROM {table};"
            )
            rc, out, err = psql(query, database)
            if rc != 0:
                return ModelTableHealthResult(
                    table_name=table,
                    status="MISSING",
                    drizzle_defined=drizzle_defined,
                    message=f"query error: {err[:200]}",
                )
            parts = out.split("|")
            if len(parts) < 3:
                return ModelTableHealthResult(
                    table_name=table,
                    status="MISSING",
                    drizzle_defined=drizzle_defined,
                    message="unexpected query output",
                )
            try:
                row_count = int(parts[0])
            except ValueError:
                row_count = 0
            latest = parts[1] if parts[1] else None
            status = parts[2]
            return ModelTableHealthResult(
                table_name=table,
                row_count=row_count,
                latest_row=latest,
                status=status,
                drizzle_defined=drizzle_defined,
            )

    # No timestamp column found — table has no freshness metadata
    return ModelTableHealthResult(
        table_name=table,
        status="UNKNOWN",
        drizzle_defined=drizzle_defined,
        message="no timestamp column found: freshness cannot be determined",
    )


def _get_all_tables(
    database: str, psql: PsqlRunner | None = None
) -> tuple[list[str], str]:
    """Return ``(table_names, scan_error)`` for the public schema of ``database``.

    OMN-14526: this previously returned a bare ``[]`` on BOTH a failed psql probe
    (``rc != 0`` — unreachable host, wrong container, auth failure) and a genuinely
    table-less database, discarding stderr entirely. The caller could not tell "I
    checked and found nothing" from "I checked nothing", so an unreachable database
    was aggregated as ``tables_empty=0`` — a clean bill of health. That fail-open
    path is why five empty ledger tables (OMN-14525) went undetected indefinitely.

    The two cases are now distinct:
      * ``rc != 0``       -> ``([], "<reason>")``  the probe FAILED; caller fails closed.
      * ``rc == 0``, no rows -> ``([], "<reason>")``  a projection DB with zero tables
        means the probe is pointed at nothing real; also a scan failure, not health.
      * ``rc == 0``, rows    -> ``([...], "")``     a genuine scan.
    """
    psql = psql or _psql
    rc, out, err = psql(
        "SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY tablename;",
        database,
    )
    if rc != 0:
        reason = err.strip() or f"psql exited {rc} with no stderr"
        return [], f"table scan failed on database {database!r}: {reason}"
    tables = [line.strip() for line in out.splitlines() if line.strip()]
    if not tables:
        return [], (
            f"table scan on database {database!r} returned zero tables — "
            "the probe is not reaching a populated database"
        )
    return tables, ""


def _check_alembic_migration(
    repo: str,
    database: str,
    versions_path: str,
    omni_home: str,
    psql: PsqlRunner | None = None,
) -> ModelMigrationStateResult:
    """Check Alembic migration state for a repo."""
    psql = psql or _psql
    versions_dir = Path(omni_home) / repo / versions_path
    if not versions_dir.is_dir():
        return ModelMigrationStateResult(
            database=database,
            repo=repo,
            migration_tool="alembic",
            status="ERROR",
            message=f"versions dir not found: {versions_dir}",
        )
    disk_count = len(list(versions_dir.glob("*.py")))

    rc, out, err = psql(
        "SELECT count(*), version_num FROM alembic_version GROUP BY version_num;",
        database,
    )
    if rc != 0 or not out:
        return ModelMigrationStateResult(
            database=database,
            repo=repo,
            migration_tool="alembic",
            disk_migrations=disk_count,
            status="NO_TABLE",
            message=err[:200]
            if err
            else "alembic_version table missing or query failed",
        )

    rows = [r.strip() for r in out.splitlines() if r.strip()]
    if len(rows) > 1:
        return ModelMigrationStateResult(
            database=database,
            repo=repo,
            migration_tool="alembic",
            disk_migrations=disk_count,
            applied_migrations=len(rows),
            status="FAILED",
            message="multiple heads in alembic_version (branching issue)",
        )
    parts = rows[0].split("|") if rows else []
    current_head = parts[1].strip() if len(parts) >= 2 else None

    # Approximate: disk_count is total revisions, alembic_version holds 1 head
    # We treat applied_migrations = disk_count if head is present (all applied assumption)
    # A true chain walk would require parsing each file — too expensive here
    status = "CURRENT" if current_head else "NO_TABLE"
    return ModelMigrationStateResult(
        database=database,
        repo=repo,
        migration_tool="alembic",
        disk_migrations=disk_count,
        applied_migrations=disk_count if current_head else 0,
        current_head=current_head,
        status=status,
    )


def _check_drizzle_migration(
    repo: str,
    database: str,
    migrations_path: str,
    omni_home: str,
    psql: PsqlRunner | None = None,
) -> ModelMigrationStateResult:
    """Check Drizzle migration state for a repo."""
    psql = psql or _psql
    migrations_dir = Path(omni_home) / repo / migrations_path
    if not migrations_dir.is_dir():
        return ModelMigrationStateResult(
            database=database,
            repo=repo,
            migration_tool="drizzle",
            status="ERROR",
            message=f"migrations dir not found: {migrations_dir}",
        )
    disk_count = len(list(migrations_dir.glob("*.sql")))

    rc, out, err = psql(
        "SELECT count(*) FROM drizzle.__drizzle_migrations;",
        database,
    )
    if rc != 0 or not out:
        return ModelMigrationStateResult(
            database=database,
            repo=repo,
            migration_tool="drizzle",
            disk_migrations=disk_count,
            status="NO_TABLE",
            message=err[:200] if err else "__drizzle_migrations table missing",
        )
    try:
        applied = int(out.strip())
    except ValueError:
        applied = 0

    if disk_count == applied:
        status = "CURRENT"
    elif disk_count > applied:
        status = "PENDING"
    else:
        status = "AHEAD"

    return ModelMigrationStateResult(
        database=database,
        repo=repo,
        migration_tool="drizzle",
        disk_migrations=disk_count,
        applied_migrations=applied,
        status=status,
    )


def _discover_node_migration_ids(omni_home: str) -> set[str]:
    """Enumerate namespaced ids for every vendored node-owned migration on disk.

    Walks ``<omni_home>/omnimarket/src/omnimarket/nodes/<node>/migrations/*.sql``
    and returns the set of ids the forward-migration runner records in
    ``public.schema_migrations`` (``node:<node>:<filename>``). When omni_home IS
    the omnimarket repo root (running in-tree), the embedded ``omnimarket/``
    segment is absent — both layouts are probed.
    """
    roots = (
        Path(omni_home) / _NODE_MIGRATION_REPO,
        Path(omni_home),
    )
    ids: set[str] = set()
    for root in roots:
        for sql_file in sorted(root.glob(_NODE_MIGRATION_GLOB)):
            node_name = sql_file.parent.parent.name
            ids.add(f"{_NODE_MIGRATION_ID_PREFIX}{node_name}:{sql_file.name}")
        if ids:
            break
    return ids


def _check_node_migrations(
    database: str, omni_home: str, psql: PsqlRunner | None = None
) -> ModelMigrationStateResult:
    """Detect vendored node migrations that were never applied to a lane.

    OMN-13636 (WS-F Phase 4): node-owned SQL is vendored into the deploy tree but
    a warm-volume forward-migration run can silently skip a new file (the
    one-shot runner never re-ran, or the sentinel stayed TRUE from a prior run).
    The result is a file on disk with no row in ``public.schema_migrations`` and
    a projection node writing to a stale schema (``UndefinedColumn``). This check
    compares the on-disk vendored set against the applied set and reports PENDING
    — naming the exact missing files — so the gap fails loud instead of silent.
    """
    psql = psql or _psql
    disk_ids = _discover_node_migration_ids(omni_home)
    if not disk_ids:
        return ModelMigrationStateResult(
            database=database,
            repo=_NODE_MIGRATION_REPO,
            migration_tool="node-vendored",
            status="ERROR",
            message=(
                "no node-owned migration source tree resolvable under "
                f"{omni_home!r}: cannot verify application gap"
            ),
        )

    rc, out, err = psql(
        "SELECT migration_id FROM public.schema_migrations "
        f"WHERE migration_id LIKE '{_NODE_MIGRATION_ID_PREFIX}%';",
        database,
    )
    if rc != 0:
        return ModelMigrationStateResult(
            database=database,
            repo=_NODE_MIGRATION_REPO,
            migration_tool="node-vendored",
            disk_migrations=len(disk_ids),
            status="NO_TABLE",
            message=err[:200]
            if err
            else "schema_migrations table missing or query failed",
        )

    applied_ids = {line.strip() for line in out.splitlines() if line.strip()}
    missing = sorted(disk_ids - applied_ids)
    applied_count = len(disk_ids & applied_ids)

    if missing:
        preview = ", ".join(missing[:5])
        if len(missing) > 5:
            preview += f", … (+{len(missing) - 5} more)"
        return ModelMigrationStateResult(
            database=database,
            repo=_NODE_MIGRATION_REPO,
            migration_tool="node-vendored",
            disk_migrations=len(disk_ids),
            applied_migrations=applied_count,
            status="PENDING",
            message=(
                f"{len(missing)} vendored node migration(s) on disk with no "
                f"schema_migrations row (never applied): {preview}"
            ),
        )

    return ModelMigrationStateResult(
        database=database,
        repo=_NODE_MIGRATION_REPO,
        migration_tool="node-vendored",
        disk_migrations=len(disk_ids),
        applied_migrations=applied_count,
        status="CURRENT",
    )


# ---------------------------------------------------------------------------
# Migration bucket classification (OMN-13717)
# ---------------------------------------------------------------------------
# A migration result carries a fine-grained status; the sweep summary buckets
# them into current / pending / failed. The previous aggregation only counted the
# literal CURRENT / PENDING / FAILED statuses, so a sweep where every database
# errored (versions-dir-missing => ERROR, unreachable DB => NO_TABLE) silently
# left all three buckets at 0 — hiding the failure. ERROR and NO_TABLE are
# failure states and roll into ``failed``; AHEAD rolls into ``pending``.
_MIGRATION_CURRENT_STATES = frozenset({"CURRENT"})
_MIGRATION_PENDING_STATES = frozenset({"PENDING", "AHEAD"})
_MIGRATION_FAILED_STATES = frozenset({"FAILED", "NO_TABLE", "ERROR"})


def _classify_migration_buckets(
    results: list[ModelMigrationStateResult],
) -> tuple[int, int, int]:
    """Classify migration results into ``(current, pending, failed)`` counts."""
    current = pending = failed = 0
    for m in results:
        if m.status in _MIGRATION_CURRENT_STATES:
            current += 1
        elif m.status in _MIGRATION_PENDING_STATES:
            pending += 1
        elif m.status in _MIGRATION_FAILED_STATES:
            failed += 1
    return current, pending, failed


# ---------------------------------------------------------------------------
# Handler
# ---------------------------------------------------------------------------


class NodeDatabaseSweep:
    """Scan projection tables and migration state across all ONEX databases."""

    def __init__(
        self,
        psql_runner: PsqlRunner | None = None,
        claim_counter: Callable[[str], int] | None = None,
        size_connect: SizeConnect | None = None,
        record_connect: SizeConnect | None = None,
        size_limit_record: LimitRecordRead | None = None,
    ) -> None:
        """Wire the psql probe collaborator.

        Production leaves ``psql_runner`` None → the helpers resolve the live
        module-level ``_psql`` at call time (so existing tests that ``patch`` the
        module global keep working). Tests may inject a fake here that returns
        synthetic rows instead (OMN-13676 seam). The runner is stored as-is —
        NOT eagerly resolved to ``_psql`` — so a post-construction patch of the
        module global is still honored.
        """
        self._psql_runner: PsqlRunner | None = psql_runner
        self._claim_counter: Callable[[str], int] | None = claim_counter
        self._size_connect: SizeConnect | None = size_connect
        # None reads the settings store the process declares (OMN-28763).
        self._size_limit_record: LimitRecordRead | None = size_limit_record
        self._record_connect: SizeConnect | None = record_connect
        # In-process stamp for the runtime-tick schedule, the idiom
        # node_retention_cleanup uses.
        self._last_size_run: dt.datetime | None = None

    def _read_claim_row_count(
        self, delivery_id: UUID, dry_run: bool
    ) -> DatabaseSweepResult:
        """Answer only the claim row count; a failed read is an error, not zero."""
        counter = self._claim_counter or count_sweep_claim_rows
        try:
            count = counter(str(delivery_id))
        except DeclaredRowCountError as exc:
            return DatabaseSweepResult(
                status="error", dry_run=dry_run, claim_read_error=str(exc)
            )
        return DatabaseSweepResult(
            status="healthy", dry_run=dry_run, claim_row_count=count
        )

    def _fetch_run_rows(
        self,
        block: Mapping[str, Any],
        schema: str,
        statement: str,
        correlation_id: UUID,
    ) -> list[tuple[Any, ...]]:
        """One read-only read of one declared table by correlation id."""
        ref = str(block["database_url_secret_ref"])
        dsn = declared_setting(ref.removeprefix("env:"))
        if not ref.startswith("env:") or not dsn or dsn.startswith("$"):
            raise DeclaredRowCountError(f"no address for {ref.removeprefix('env:')}")
        connect = self._record_connect or connect_read_only
        conn: Any = None
        try:
            conn = connect(dsn)
            conn.set_session(readonly=True)
            with conn.cursor() as cur:
                cur.execute(
                    read_sql_composer.SQL(statement).format(
                        table=read_sql_composer.Identifier(schema, block["table"]),
                        column=read_sql_composer.Identifier(
                            block["correlation_column"]
                        ),
                    ),
                    (str(correlation_id),),
                )
                return list(cur.fetchall())
        except Exception as exc:
            # The message can carry the address, so only the class and code leave.
            code = getattr(exc, "pgcode", None)
            raise DeclaredRowCountError(
                type(exc).__name__ + (f" ({code})" if code else "")
            ) from None
        finally:
            if conn is not None:
                conn.close()

    def _claim_rows(
        self, block: Mapping[str, Any], correlation_id: UUID
    ) -> list[ModelClaimRow]:
        """Every claim table row of the run; the schema is the owning node's."""
        (declared,) = [
            d
            for d in iter_contract_relation_declarations()
            if d.node == block["table_owner"] and d.relation == block["table"]
        ]
        rows = self._fetch_run_rows(
            block,
            declared.schema,
            "SELECT delivery_id, claimed_at, COALESCE(terminal_json, '') <> '' "
            "FROM {table} WHERE {column} = %s ORDER BY claimed_at, delivery_id",
            correlation_id,
        )
        result: list[ModelClaimRow] = []
        for delivery_id, claimed_at, held in rows:
            # A row beside a command's own claim is keyed "<kind>:<delivery id>...".
            kind = delivery_id.split(":", 1)[0] if ":" in delivery_id else "claim"
            result.append(
                ModelClaimRow(
                    delivery_id=delivery_id,
                    row_kind=kind,
                    # The stored value is "<time>#<attempt token>".
                    claimed_at=claimed_at.split("#", 1)[0] if claimed_at else None,
                    final_answer_held=(
                        held if kind in block["answer_row_kinds"] else None
                    ),
                )
            )
        return result

    def _ledger_records(
        self, block: Mapping[str, Any], correlation_id: UUID
    ) -> list[ModelLedgerRecord]:
        """Every event ledger record of the run."""
        rows = self._fetch_run_rows(
            block,
            block["schema"],
            "SELECT topic, partition, kafka_offset, event_timestamp, "
            "ledger_written_at, envelope_id FROM {table} WHERE {column} = %s "
            "ORDER BY ledger_written_at, topic, partition, kafka_offset",
            correlation_id,
        )
        return [
            ModelLedgerRecord(
                topic=topic,
                partition=partition,
                offset=offset,
                event_time=event_time.isoformat() if event_time else None,
                written_at=written_at.isoformat(),
                envelope_id=str(envelope_id) if envelope_id else None,
            )
            for topic, partition, offset, event_time, written_at, envelope_id in rows
        ]

    def _read_run_records(
        self, correlation_id: UUID, dry_run: bool
    ) -> DatabaseSweepResult:
        """Answer one run's claim rows and ledger records; an unread one is None."""
        declared = load_contract(NODES_DIR / "node_database_sweep" / "contract.yaml")[
            "run_record_read"
        ]
        result = DatabaseSweepResult(status="healthy", dry_run=dry_run)
        try:
            result.claim_rows = self._claim_rows(declared["claims"], correlation_id)
        except DeclaredRowCountError as exc:
            result.status, result.claim_read_error = "error", str(exc)
        try:
            result.ledger_records = self._ledger_records(
                declared["ledger"], correlation_id
            )
        except DeclaredRowCountError as exc:
            result.status, result.ledger_read_error = "error", str(exc)
        return result

    def _read_table_sizes(self, dry_run: bool) -> DatabaseSweepResult:
        """Answer only the declared databases' sizes; any unread one is an error."""
        sizes = read_declared_table_sizes(connect=self._size_connect)
        limited = judge_declared_database_sizes(sizes, self._size_limit_record)
        failed = any(s.alarm or s.error for s in sizes)
        over = any(j.size_alarm for j in limited)
        return DatabaseSweepResult(
            status="error" if failed else "issues_found" if over else "healthy",
            dry_run=dry_run,
            table_size_results=sizes,
            size_limit_results=limited,
        )

    def _read_record_keys(self, dry_run: bool) -> DatabaseSweepResult:
        """Answer only the declared record keys; an unreadable read is an error."""
        reading = read_declared_record_keys(connect=self._size_connect)
        failed = bool(reading.alarm or reading.error)
        issues = any(
            not key.key_present
            or not key.key_valid
            or key.rows_with_empty_second_key is None
            or key.rows_with_empty_second_key > 0
            for key in reading.keys
        )
        return DatabaseSweepResult(
            status="error" if failed else "issues_found" if issues else "healthy",
            dry_run=dry_run,
            record_key_results=reading,
        )

    def _size_run_is_due(self, now: dt.datetime) -> bool:
        interval = dt.timedelta(seconds=table_size_interval_seconds())
        if self._last_size_run is not None and now - self._last_size_run < interval:
            return False
        self._last_size_run = now
        return True

    async def handle_async(
        self, request: DatabaseSweepRequest | ModelRuntimeTick
    ) -> DatabaseSweepResult | None:
        """Runtime entry point: the blocking reads run off the event loop."""
        return await asyncio.to_thread(self._dispatch, request)

    @overload
    def handle(self, request: DatabaseSweepRequest) -> DatabaseSweepResult: ...

    @overload
    def handle(self, request: ModelRuntimeTick) -> DatabaseSweepResult | None: ...

    def handle(
        self, request: DatabaseSweepRequest | ModelRuntimeTick
    ) -> DatabaseSweepResult | None:
        return self._dispatch(request)

    def _dispatch(
        self, request: DatabaseSweepRequest | ModelRuntimeTick
    ) -> DatabaseSweepResult | None:
        if isinstance(request, ModelRuntimeTick):
            if not self._size_run_is_due(request.now.astimezone(dt.UTC)):
                return None
            return self._read_table_sizes(dry_run=False)
        if request.record_keys:
            return self._read_record_keys(request.dry_run)
        if request.table_sizes:
            return self._read_table_sizes(request.dry_run)
        if request.claim_delivery_id is not None:
            return self._read_claim_row_count(
                request.claim_delivery_id, request.dry_run
            )
        if request.claim_correlation_id is not None:
            return self._read_run_records(request.claim_correlation_id, request.dry_run)
        omni_home = request.omni_home or os.environ.get("OMNI_HOME", "")
        analytics_db = "omnidash_analytics"

        drizzle_tables = _get_drizzle_tables(omni_home)

        # Phase 1 + 2: table health
        table_results: list[ModelTableHealthResult] = []
        table_scan_error = ""
        if request.table:
            scan_tables = [request.table]
        else:
            scan_tables, table_scan_error = _get_all_tables(
                analytics_db, self._psql_runner
            )

        for tbl in scan_tables:
            result = _check_table(
                tbl,
                analytics_db,
                request.staleness_threshold_hours,
                drizzle_tables,
                request.staleness_thresholds,
                self._psql_runner,
            )
            table_results.append(result)

        # Mark Drizzle-defined tables that are missing from DB
        db_table_names = {r.table_name for r in table_results}
        for missing in drizzle_tables - db_table_names:
            if request.table is None or request.table == missing:
                table_results.append(
                    ModelTableHealthResult(
                        table_name=missing,
                        status="MISSING",
                        drizzle_defined=True,
                        message="defined in Drizzle schema but table does not exist in DB",
                    )
                )

        # Mark orphan tables — UNKNOWN tables stay UNKNOWN (no freshness metadata).
        # OMN-14526: EMPTY is also preserved. An empty table that happens to be absent
        # from the Drizzle schema is still EMPTY — that is the load-bearing fact, and
        # ORPHAN is not an issue state, so overwriting it here would re-hide exactly
        # the empty ledger tables this sweep exists to surface.
        for r in table_results:
            if not r.drizzle_defined and r.status not in (
                "MISSING",
                "UNKNOWN",
                "EMPTY",
            ):
                # Rebuild as ORPHAN
                table_results[table_results.index(r)] = ModelTableHealthResult(
                    table_name=r.table_name,
                    row_count=r.row_count,
                    latest_row=r.latest_row,
                    status="ORPHAN",
                    drizzle_defined=False,
                    message="exists in DB but not in Drizzle schema",
                )

        # Phase 3: migration tracking
        migration_results: list[ModelMigrationStateResult] = []
        for repo, database, path in _ALEMBIC_REPOS:
            migration_results.append(
                _check_alembic_migration(
                    repo, database, path, omni_home, self._psql_runner
                )
            )
        for repo, database, path in _DRIZZLE_REPOS:
            migration_results.append(
                _check_drizzle_migration(
                    repo, database, path, omni_home, self._psql_runner
                )
            )
        # Node-owned vendored migrations (OMN-12559 / OMN-13636 application-gap
        # detection): a file vendored into the deploy tree but never recorded in
        # schema_migrations is the silent-skip failure mode that left
        # delegation_events without context_pack_hash. Surface it as PENDING.
        migration_results.append(
            _check_node_migrations(_NODE_MIGRATION_DB, omni_home, self._psql_runner)
        )

        # Aggregation
        status_counts: dict[str, int] = {}
        for r in table_results:
            status_counts[r.status] = status_counts.get(r.status, 0) + 1

        mig_status_counts: dict[str, int] = {}
        for m in migration_results:
            mig_status_counts[m.status] = mig_status_counts.get(m.status, 0) + 1

        migrations_current, migrations_pending, migrations_failed = (
            _classify_migration_buckets(migration_results)
        )

        has_issues = (
            status_counts.get("STALE", 0) > 0
            or status_counts.get("EMPTY", 0) > 0
            or status_counts.get("MISSING", 0) > 0
            or mig_status_counts.get("PENDING", 0) > 0
            or mig_status_counts.get("FAILED", 0) > 0
            or mig_status_counts.get("NO_TABLE", 0) > 0
            or mig_status_counts.get("ERROR", 0) > 0
        )

        # OMN-14526: fail CLOSED. A scan that could not run is an ``error``, never a
        # zero-count clean bill of health — the counts below are meaningless when
        # nothing was scanned, so they must not be the only thing the caller sees.
        if table_scan_error:
            status = "error"
        elif has_issues:
            status = "issues_found"
        else:
            status = "healthy"

        return DatabaseSweepResult(
            table_results=table_results,
            migration_results=migration_results,
            tables_healthy=status_counts.get("HEALTHY", 0),
            tables_stale=status_counts.get("STALE", 0),
            tables_empty=status_counts.get("EMPTY", 0),
            tables_missing=status_counts.get("MISSING", 0),
            tables_orphan=status_counts.get("ORPHAN", 0),
            tables_unknown=status_counts.get("UNKNOWN", 0),
            migrations_current=migrations_current,
            migrations_pending=migrations_pending,
            migrations_failed=migrations_failed,
            status=status,
            dry_run=request.dry_run,
            table_scan_error=table_scan_error,
        )
