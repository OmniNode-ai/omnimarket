# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""NodeRetentionCleanup — Prunes stale projection table records.

Retention targets and windows are declared in contract.yaml. This handler
reads those declarations at startup — changing retention policy requires a
contract change, not a code change.

ONEX node type: EFFECT — performs database writes (side effects).

In dry-run mode, estimates rows to delete without executing DELETE statements.

Nothing is removed by default (OMN-28366). A table's keep window comes from the
settings store (``table_limits``) and from nowhere else; a table with no limit
keeps every row and the run says so. A removal is committed only after the rows
it returned are written to an encrypted archive and read back equal. A store
that cannot be read, and a scheduled run with no database address, are errors. A
table over its stored ``max_bytes`` is reported as grown past its limit.

Tenant seam (OMN-15797 AC3): ``agent_routing_decisions`` is RLS-covered
(``node_projection_routing_decision`` migration
``0022_agent_routing_decisions_tenant_id_and_rls.sql``). With ``app.tenant_id``
unset, the policy predicate is NULL and every ``DELETE`` matches zero rows and
every dry-run ``COUNT(*)`` reports zero — retention would report "OK, deleted
0 rows" forever while the table grew without bound. The GUC is therefore set
as the first statement of the same transaction the targets run in.

Setting it is safe for the identity retention actually runs as today: an
owner/superuser connection bypasses RLS entirely and is unaffected, while a
non-superuser connection goes from deleting nothing to deleting its tenant's
aged rows. There is no configuration under which this narrows a delete that
was previously working.

Batched targets (OMN-17427): a target with ``batch_size`` deletes at most that
many rows per statement, each batch its own committed transaction with the
tenant GUC set first, until a short batch or ``max_batches``. A large table is
pruned in short transactions instead of one long lock-holding DELETE. Every
target runs in its own transaction, so a target that fails (a table absent on
this database) is rolled back and reported without aborting the others.

A target naming a ledger, credential, tenant registry or migration history
table is refused at load: retention never removes those rows.

Schedule (OMN-17427): the platform runtime tick runs the cleanup once per
``schedule.run_interval_seconds`` against the database named by the
contract's ``schedule.database_url_env``, and the run's result is published on
the completed topic, one event per run with rows removed per table.

Run budget (OMN-17427): the handler is synchronous and the runtime calls it on
its event loop, so a run that deletes a large backlog in one go stops the
loop, and with it the health endpoint, the Kafka consumers and every other
handler, until the run ends. Observed on the lab dev lane 2026-10-21: the
first tick after a restart deleted a backlog for 8.7 minutes, the container
answered no health probe, and Docker marked it unhealthy. A scheduled run
therefore carries ``schedule.max_run_seconds``: a batched target stops after
the first committed batch that ends past the budget (always at least one
batch, so every run makes progress), and the next tick resumes after
``schedule.backlog_retry_seconds`` instead of waiting out
``run_interval_seconds``. A manual run has no budget unless it names one.

The budget alone does not free the loop: on the same lane one 10,000-row batch
of the consumer_flow_windows delete was measured at over 34 seconds (IO wait on
a 32 GB table), and every run takes at least one batch. So the runtime entry
point, ``handle_async``, runs the run in a worker thread and the event loop
keeps serving the health endpoint and the consumers while it deletes. A tick
that arrives while a run is still in its thread is skipped, never queued.
``handle`` stays the synchronous entry point for the CLI and the tests.

File retention (OMN-17427): a run with ``include_files`` also retires the
contract's ``retention_policy.file_retention`` paths through
``NodeFileRetention`` and adds files and bytes removed and archived to the same
completed event, so one timer per host covers the tables and the files. The
runtime tick does not set it: the file paths belong to the host, so the host's
timer runs ``python -m omnimarket.nodes.node_retention_cleanup --files``.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import hashlib
import logging
import os
import sys
import threading
import time
import uuid
from collections.abc import Mapping
from enum import StrEnum
from pathlib import Path
from typing import Any, Protocol, overload

import yaml
from omnibase_infra.runtime.models.model_runtime_tick import ModelRuntimeTick
from pydantic import BaseModel, ConfigDict, Field

from omnimarket.nodes.node_retention_cleanup.handlers.archive_root_setting import (
    stored_archive_root,
)
from omnimarket.nodes.node_retention_cleanup.handlers.handler_cache_tree_retention import (
    NodeCacheTreeRetention,
    load_cache_tree_policy,
)
from omnimarket.nodes.node_retention_cleanup.handlers.handler_file_retention import (
    FileRetentionEntry,
    FileRetentionRequest,
    FileRetentionResult,
    NodeFileRetention,
    default_host,
    load_file_policy,
)
from omnimarket.nodes.node_retention_cleanup.handlers.removed_rows_archive import (
    ArchiveRefusedError,
    RemovedRowsArchive,
    open_archive,
)
from omnimarket.nodes.node_retention_cleanup.handlers.table_limits import (
    TableLimitsUnreadableError,
    read_table_limits,
)
from omnimarket.nodes.node_retention_cleanup.models.model_cache_tree_retention import (
    CacheTreeItemResult,
    CacheTreeRequest,
    CacheTreeResult,
)
from omnimarket.nodes.node_retention_cleanup.models.model_file_retention import (
    FileRetentionItemResult,
)
from omnimarket.nodes.node_retention_cleanup.models.model_table_limit import (
    ModelTableLimit,
)
from omnimarket.projection.tenant_isolation import (
    TENANT_GUC,
    resolve_rls_read_tenant,
)

_log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Retention targets — loaded from contract.yaml at import time.
# Table names owned by their respective projection migration files.
# Update the allowlist only when adding a new projection table.
# ---------------------------------------------------------------------------

_ALLOWED_TABLES: frozenset[str] = frozenset(
    [
        "agent_actions",
        "agent_routing_decisions",
        "omninode_internal.consumer_flow_windows",
    ]
)

# Retention never removes ledger, credential, tenant registry or migration
# history rows, whatever a contract declares.
_PROTECTED_MARKERS: tuple[str, ...] = (
    "ledger",
    "credential",
    "secret",
    "tenant",
    "migration",
)

_CONTRACT_PATH = Path(__file__).resolve().parent.parent / "contract.yaml"


class RetentionTarget(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", populate_by_name=True)

    schema_name: str = Field(default="public", alias="schema")
    table: str
    column: str
    # Set for a run from the table's stored limit; the contract declares no window.
    retention_days: int = 0
    batch_size: int = Field(default=0, ge=0)
    max_batches: int = Field(default=1000, ge=1)
    # An indexed column that rises with insertion. Each batch walks it from
    # the oldest end, so a table with no index on ``column`` is not scanned
    # whole for every batch.
    batch_order_column: str = ""
    topic_column: str = ""
    high_volume_topics: tuple[str, ...] = Field(default_factory=tuple)
    high_volume_retention_days: int = 0
    never_store_topics: tuple[str, ...] = Field(default_factory=tuple)

    @property
    def qualified_name(self) -> str:
        if self.schema_name == "public":
            return self.table
        return f"{self.schema_name}.{self.table}"


class RetentionSchedule(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    run_interval_seconds: int = Field(ge=60)
    database_url_env: str
    dry_run: bool = False
    # Wall-clock a scheduled run may spend deleting before it yields the event
    # loop. 0 disables the budget.
    max_run_seconds: float = Field(default=0, ge=0)
    # How soon the tick may start the next run while the last one left a
    # backlog (ended on a full batch). The loop gets this long between runs.
    backlog_retry_seconds: int = Field(default=30, ge=5)


_monotonic = time.monotonic


_SCHEDULE_CACHE_MAX = 8
_schedule_cache: dict[tuple[Path, str], RetentionSchedule] = {}


def terminal_event_topic(contract_path: Path = _CONTRACT_PATH) -> str:
    """The topic the contract declares as the node's terminal event (an errored run's alarm rides on it)."""
    raw = yaml.safe_load(contract_path.read_text()) or {}
    topic = raw.get("terminal_event")
    if not isinstance(topic, str) or not topic.strip():
        raise ValueError("the contract declares no terminal event")
    return topic


def contract_schedule(contract_path: Path = _CONTRACT_PATH) -> RetentionSchedule:
    """Return the contract's schedule, parsing an unchanged file once.

    The runtime tick gates on this every tick; a full YAML parse per tick held about
    10.6 percent of the shared dev runtime's CPU samples (OMN-26152). The cache key is
    the path and the sha256 of the text, so an edited file is parsed again.
    """
    text = contract_path.read_text()
    key = (contract_path, hashlib.sha256(text.encode()).hexdigest())
    cached = _schedule_cache.get(key)
    if cached is not None:
        return cached
    raw = yaml.safe_load(text) or {}
    schedule = RetentionSchedule.model_validate(
        (raw.get("retention_policy") or {})["schedule"]
    )
    if len(_schedule_cache) >= _SCHEDULE_CACHE_MAX:
        _schedule_cache.pop(next(iter(_schedule_cache)))
    _schedule_cache[key] = schedule
    return schedule


def _load_targets(
    contract_path: Path = _CONTRACT_PATH,
    allowed: frozenset[str] = _ALLOWED_TABLES,
) -> list[RetentionTarget]:
    """Load retention targets from the node's contract.yaml.

    Raises RuntimeError when the contract is missing or the retention_policy
    block is absent — retention must always be contract-driven.
    """
    if not contract_path.exists():
        msg = f"contract.yaml not found at {contract_path}"
        raise RuntimeError(msg)
    raw = yaml.safe_load(contract_path.read_text())
    policy = (raw or {}).get("retention_policy") or {}
    raw_targets = policy.get("targets") or []
    if not raw_targets:
        msg = (
            f"contract.yaml at {contract_path} does not declare a "
            "retention_policy.targets block"
        )
        raise RuntimeError(msg)
    targets: list[RetentionTarget] = []
    for entry in raw_targets:
        table = entry.get("table", "")
        schema = entry.get("schema", "public") or "public"
        qualified = table if schema == "public" else f"{schema}.{table}"
        if any(m in table.lower() for m in _PROTECTED_MARKERS):
            msg = (
                f"retention target {qualified} is a protected table (ledger, "
                "credential, tenant registry or migration history); refused"
            )
            raise RuntimeError(msg)
        if qualified not in allowed:
            _log.warning("Table %s not in allowlist — skipping", qualified)
            continue
        targets.append(
            RetentionTarget(
                schema_name=schema,
                table=table,
                column=entry.get("column", "created_at"),
                topic_column=entry.get("topic_column", "") or "",
                high_volume_topics=tuple(entry.get("high_volume_topics", []) or []),
                high_volume_retention_days=int(
                    entry.get("high_volume_retention_days", 0) or 0
                ),
                never_store_topics=tuple(entry.get("never_store_topics", []) or []),
                batch_size=int(entry.get("batch_size", 0) or 0),
                max_batches=int(entry.get("max_batches", 1000) or 1000),
                batch_order_column=entry.get("batch_order_column", "") or "",
            )
        )
    return targets


_RETENTION_TARGETS: list[RetentionTarget] = _load_targets()


# ---------------------------------------------------------------------------
# Enums
# ---------------------------------------------------------------------------


class EnumCleanupStatus(StrEnum):
    OK = "ok"
    DRY_RUN = "dry_run"
    NO_DB = "no_db"
    ERROR = "error"


# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------


class RetentionCleanupRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    dry_run: bool = Field(
        default=False, description="Estimate deletes without executing"
    )
    db_url: str = Field(
        default="",
        description="PostgreSQL connection URL; empty = skip DB operations",
    )
    max_run_seconds: float = Field(
        default=0,
        ge=0,
        description=(
            "Wall-clock budget for the batched deletes of one run; 0 = none. "
            "A batched target stops after the first batch that ends past it."
        ),
    )
    include_files: bool = Field(
        default=False,
        description="Also retire the contract's file_retention paths on this host",
    )
    file_entries: list[FileRetentionEntry] | None = Field(
        default=None, description="Override the contract's file entries (tests)"
    )
    file_only: tuple[str, ...] = Field(
        default_factory=tuple, description="Run only these file entries; empty = all"
    )
    file_now: dt.datetime | None = None
    file_host: str = ""
    file_archive_root: str = Field(
        default="", description="Archive tree; empty = the contract's archive_root_env"
    )


class RetentionTableResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    table: str
    rows_deleted: int = Field(default=0)
    batches: int = Field(default=0)
    estimated: bool = Field(default=False, description="True when dry_run=True")
    error: str = Field(default="")
    backlog_remaining: bool = Field(
        default=False,
        description="The run ended on a full batch (budget or max_batches), so aged rows may remain",
    )


class RetentionTableGrowth(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    table: str
    size_bytes: int = Field(default=0)
    max_bytes: int
    error: str = Field(default="", description="The size could not be read")


class RetentionCleanupResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    status: EnumCleanupStatus
    tables: list[RetentionTableResult] = Field(default_factory=list)
    total_deleted: int = Field(default=0)
    dry_run: bool = Field(default=False)
    message: str = Field(default="")
    backlog_remaining: bool = Field(
        default=False, description="Any table ended its run on a full batch"
    )
    kept_without_limit: list[str] = Field(
        default_factory=list,
        description="Tables with no stored keep window: every row stayed",
    )
    grown: list[RetentionTableGrowth] = Field(
        default_factory=list,
        description="Tables over their stored size, or whose size could not be read",
    )
    files: FileRetentionResult | None = None
    cache_trees: CacheTreeResult | None = None
    files_removed: int = Field(default=0)
    bytes_removed: int = Field(default=0)
    files_archived: int = Field(default=0)
    bytes_archived: int = Field(default=0)


# ---------------------------------------------------------------------------
# Handler
# ---------------------------------------------------------------------------


class NodeRetentionCleanup:
    """Prunes stale records from declared projection tables.

    Applies three deletion passes per target table when contract specifies them:
      1. never_store_topics — delete ALL rows regardless of age
      2. high_volume_topics — delete rows older than high_volume_retention_days
      3. general retention — delete remaining rows older than retention_days

    In dry-run mode (--dry-run), runs COUNT(*) queries instead of DELETE and
    rolls back without modifying any data.
    """

    def __init__(self) -> None:
        # In-process stamp for the runtime-tick schedule, the idiom
        # node_consumer_flow_prune_effect uses: the stamp moves only when a
        # run proceeds, so a skipped tick never resets the interval.
        self._last_scheduled_run: dt.datetime | None = None
        # The last scheduled run ended on a full batch: the next tick resumes
        # after ``backlog_retry_seconds`` and not after the full interval.
        self._backlog_pending = False
        # Held for the whole of a run. ``handle_async`` runs ``handle`` in a
        # worker thread, so two dispatches could otherwise both pass the gate.
        self._run_lock = threading.Lock()

    @overload
    async def handle_async(
        self, request: RetentionCleanupRequest
    ) -> RetentionCleanupResult | None: ...

    @overload
    async def handle_async(
        self, request: ModelRuntimeTick
    ) -> RetentionCleanupResult | None: ...

    async def handle_async(
        self, request: RetentionCleanupRequest | ModelRuntimeTick
    ) -> RetentionCleanupResult | None:
        """Runtime entry point: the blocking deletes run off the event loop.

        Returns ``None`` without running when a run is still in progress.
        """
        return await asyncio.to_thread(self._handle_unless_running, request)

    def _handle_unless_running(
        self, request: RetentionCleanupRequest | ModelRuntimeTick
    ) -> RetentionCleanupResult | None:
        if not self._run_lock.acquire(blocking=False):
            _log.info("retention_cleanup: a run is still in progress; skipped")
            return None
        try:
            return self._handle_locked(request)
        finally:
            self._run_lock.release()

    @overload
    def handle(self, request: RetentionCleanupRequest) -> RetentionCleanupResult: ...

    @overload
    def handle(self, request: ModelRuntimeTick) -> RetentionCleanupResult | None: ...

    def handle(
        self, request: RetentionCleanupRequest | ModelRuntimeTick
    ) -> RetentionCleanupResult | None:
        with self._run_lock:
            return self._handle_locked(request)

    def _handle_locked(
        self, request: RetentionCleanupRequest | ModelRuntimeTick
    ) -> RetentionCleanupResult | None:
        scheduled = isinstance(request, ModelRuntimeTick)
        if isinstance(request, ModelRuntimeTick):
            gated = self._gate_scheduled_run(request)
            if gated is None:
                return None
            request = gated
            if not gated.db_url:
                _log.warning(
                    "retention_cleanup: %s is not set in this runtime; no table is pruned",
                    contract_schedule().database_url_env,
                )
        result = self._run(request)
        if scheduled:
            self._backlog_pending = result.backlog_remaining
            if result.status == EnumCleanupStatus.NO_DB:
                result = result.model_copy(
                    update={
                        "status": EnumCleanupStatus.ERROR,
                        "message": (
                            f"{contract_schedule().database_url_env} is not set in "
                            "this runtime; no table is pruned or measured"
                        ),
                    }
                )
        if not request.include_files:
            return result
        return self._with_files(result, request)

    def _with_files(
        self, result: RetentionCleanupResult, request: RetentionCleanupRequest
    ) -> RetentionCleanupResult:
        policy = load_file_policy()
        archive_root = request.file_archive_root or os.environ.get(
            policy.archive_root_env, ""
        )
        if not request.file_archive_root:
            archive_root = (
                stored_archive_root(request.file_host or default_host(), policy)
                or archive_root
            )
        files = NodeFileRetention().handle(
            FileRetentionRequest(
                entries=request.file_entries
                if request.file_entries is not None
                else policy.entries,
                now=request.file_now or dt.datetime.now(dt.UTC),
                dry_run=request.dry_run,
                host=request.file_host,
                archive_root=archive_root,
                synced_marker=policy.synced_marker_xattr,
                only=request.file_only,
            )
        )
        failed = [
            i for i in files.items if i.status in {"error", "archive_unavailable"}
        ]
        trees = None
        tree_failed: list[CacheTreeItemResult] = []
        if request.file_entries is None:
            trees = NodeCacheTreeRetention().handle(
                CacheTreeRequest(
                    entries=load_cache_tree_policy().entries,
                    now=request.file_now or dt.datetime.now(dt.UTC),
                    dry_run=request.dry_run,
                    only=request.file_only,
                )
            )
            tree_failed = [i for i in trees.items if i.status == "error"]
        status = result.status
        if status == EnumCleanupStatus.NO_DB:
            status = (
                EnumCleanupStatus.DRY_RUN if request.dry_run else EnumCleanupStatus.OK
            )
        if failed or tree_failed:
            status = EnumCleanupStatus.ERROR
        verb = "eligible" if request.dry_run else "retired"
        report_files = files.files_eligible if request.dry_run else files.files_removed
        report_bytes = (
            sum(item.bytes_eligible for item in files.items)
            if request.dry_run
            else files.bytes_removed
        )
        return result.model_copy(
            update={
                "status": status,
                "files": files,
                "cache_trees": trees,
                "files_removed": files.files_removed
                + (trees.files_removed if trees else 0),
                "bytes_removed": files.bytes_removed
                + (trees.bytes_removed if trees else 0),
                "files_archived": files.files_archived,
                "bytes_archived": files.bytes_archived,
                "message": (
                    f"{result.message}; files: {verb} {report_files} files, "
                    f"{report_bytes} bytes, archived {files.bytes_archived} bytes"
                    + (
                        f"; cache trees: {verb} "
                        f"{sum(i.units_eligible if request.dry_run else i.units_removed for i in trees.items)} units, "
                        f"{sum(i.bytes_eligible if request.dry_run else i.bytes_removed for i in trees.items)} bytes"
                        if trees
                        else ""
                    )
                    + (
                        f"; {len(failed) + len(tree_failed)} entries failed"
                        if failed or tree_failed
                        else ""
                    )
                ),
            }
        )

    def _gate_scheduled_run(
        self, tick: ModelRuntimeTick
    ) -> RetentionCleanupRequest | None:
        schedule = contract_schedule()
        now = tick.now.astimezone(dt.UTC)
        last = self._last_scheduled_run
        wait = (
            schedule.backlog_retry_seconds
            if self._backlog_pending
            else schedule.run_interval_seconds
        )
        if last is not None and (now - last) < dt.timedelta(seconds=wait):
            return None
        self._last_scheduled_run = now
        return RetentionCleanupRequest(
            dry_run=schedule.dry_run,
            db_url=os.environ.get(schedule.database_url_env, ""),
            max_run_seconds=schedule.max_run_seconds,
        )

    def _run(self, request: RetentionCleanupRequest) -> RetentionCleanupResult:
        if not request.db_url:
            return RetentionCleanupResult(
                status=EnumCleanupStatus.NO_DB,
                message="No db_url provided — skipping retention cleanup",
                dry_run=request.dry_run,
            )

        try:
            import psycopg2  # type: ignore[import-untyped]
            from psycopg2 import sql as pgsql
        except ImportError:
            return RetentionCleanupResult(
                status=EnumCleanupStatus.ERROR,
                message="psycopg2 not installed — cannot run retention cleanup",
                dry_run=request.dry_run,
            )

        try:
            limits = read_table_limits()
        except Exception as exc:
            # Only this module's own refusal is quoted; a backend's text may
            # carry an address.
            why = (
                str(exc)
                if isinstance(exc, TableLimitsUnreadableError)
                else type(exc).__name__
            )
            message = f"the settings could not be read ({why}); nothing removed"
            _log.warning("retention_cleanup: %s", message)
            return RetentionCleanupResult(
                status=EnumCleanupStatus.ERROR,
                message=message,
                dry_run=request.dry_run,
            )

        table_results: list[RetentionTableResult] = []
        removals: list[tuple[RetentionTarget, RemovedRowsArchive | None]] = []
        kept: list[str] = []
        for declared in _RETENTION_TARGETS:
            name = declared.qualified_name
            limit = limits.get(name)
            if limit is None or limit.keep_days is None:
                kept.append(name)
                continue
            target = declared.model_copy(update={"retention_days": limit.keep_days})
            if request.dry_run:
                removals.append((target, None))
                continue
            try:
                removals.append((target, open_archive(name, limit)))
            except ArchiveRefusedError as exc:
                table_results.append(
                    RetentionTableResult(table=name, error=f"removal refused: {exc}")
                )
        if kept:
            _log.warning(
                "retention_cleanup: no limit set for %s; nothing removed",
                ", ".join(kept),
            )
        measured = {
            name: limit for name, limit in limits.items() if limit.max_bytes is not None
        }

        total_deleted = 0
        grown: list[RetentionTableGrowth] = []
        deadline = (
            _monotonic() + request.max_run_seconds if request.max_run_seconds else None
        )

        # Resolved before connecting so a refused run issues no SQL at all.
        tenant = resolve_rls_read_tenant(None, table="retention_cleanup")

        try:
            if removals or measured:
                conn = psycopg2.connect(request.db_url)
                conn.autocommit = False
                try:
                    grown = self._over_size(conn, measured)
                    for target, archive in removals:
                        if target.batch_size and archive is not None:
                            result = self._run_batched(
                                conn, pgsql, target, tenant, archive, deadline
                            )
                        else:
                            result = self._run_single(
                                conn, pgsql, target, tenant, archive
                            )
                        table_results.append(result)
                        total_deleted += result.rows_deleted
                finally:
                    conn.close()
        except Exception as exc:
            return RetentionCleanupResult(
                status=EnumCleanupStatus.ERROR,
                message=f"Database error: {exc}",
                dry_run=request.dry_run,
                tables=table_results,
                total_deleted=total_deleted,
                kept_without_limit=kept,
                grown=grown,
            )

        # A keep rule the database or its archive refused did not run: the run
        # is an error and names the table, and a scheduled tick says it in the
        # runtime log.
        refused = [t for t in table_results if t.error]
        for t in refused:
            _log.warning("retention_cleanup: %s not pruned: %s", t.table, t.error)
        for g in grown:
            _log.warning(
                "retention_cleanup: %s: %s",
                g.table,
                g.error or f"{g.size_bytes} bytes, over its limit of {g.max_bytes}",
            )
        status = EnumCleanupStatus.DRY_RUN if request.dry_run else EnumCleanupStatus.OK
        message = (
            f"Dry run: would delete {total_deleted} rows"
            if request.dry_run
            else f"Deleted {total_deleted} rows"
        )
        if kept:
            message += f"; no limit set, nothing removed: {', '.join(kept)}"
        if refused:
            status = EnumCleanupStatus.ERROR
            message += f"; not pruned: {', '.join(t.table for t in refused)}"
        if grown:
            status = EnumCleanupStatus.ERROR
            message += f"; size alarm: {', '.join(g.table for g in grown)}"
        return RetentionCleanupResult(
            status=status,
            tables=table_results,
            total_deleted=total_deleted,
            dry_run=request.dry_run,
            backlog_remaining=any(t.backlog_remaining for t in table_results),
            kept_without_limit=kept,
            grown=grown,
            message=message,
        )

    def _over_size(
        self, conn: Any, measured: Mapping[str, ModelTableLimit]
    ) -> list[RetentionTableGrowth]:
        """The tables over their stored size; a size that cannot be read is reported, never skipped.

        Read only, and only in the database the run is connected to.
        """
        grown: list[RetentionTableGrowth] = []
        for name, limit in measured.items():
            max_bytes = int(limit.max_bytes or 0)
            try:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT pg_total_relation_size(to_regclass(%s))", [name]
                    )
                    (size,) = cur.fetchone()
                if size is None:
                    grown.append(
                        RetentionTableGrowth(
                            table=name,
                            max_bytes=max_bytes,
                            error="no such table in this database",
                        )
                    )
                elif int(size) > max_bytes:
                    grown.append(
                        RetentionTableGrowth(
                            table=name, size_bytes=int(size), max_bytes=max_bytes
                        )
                    )
            except Exception as exc:
                grown.append(
                    RetentionTableGrowth(
                        table=name,
                        max_bytes=max_bytes,
                        error=f"size not read: {exc}",
                    )
                )
            finally:
                conn.rollback()
        return grown

    def _run_single(
        self,
        conn: Any,
        pgsql: Any,
        target: RetentionTarget,
        tenant: str,
        archive: RemovedRowsArchive | None,
    ) -> RetentionTableResult:
        """One transaction for the target: GUC first, every pass, archive, then commit.

        No archive means a dry run. A dry run, a failed target and a refused
        archive roll back, so none of them changes anything.
        """
        dry_run = archive is None
        removed: list[str] = []
        with conn.cursor() as cur:
            # First statement of this transaction: set_config's is_local=true
            # scopes the GUC to it, and every pass of the target runs inside it.
            cur.execute("SELECT set_config(%s, %s, true)", (TENANT_GUC, tenant))
            result = self._run_target(
                cur, pgsql, target, dry_run=dry_run, removed=removed
            )
        if archive is None or result.error:
            conn.rollback()
            return result
        try:
            _archive_removed(archive, removed, result.rows_deleted)
        except ArchiveRefusedError as exc:
            conn.rollback()
            return RetentionTableResult(
                table=target.qualified_name, error=f"removal refused: {exc}"
            )
        conn.commit()
        return result

    def _run_batched(
        self,
        conn: Any,
        pgsql: Any,
        target: RetentionTarget,
        tenant: str,
        archive: RemovedRowsArchive,
        deadline: float | None = None,
    ) -> RetentionTableResult:
        """Delete aged rows ``batch_size`` at a time, one committed transaction each.

        ``deadline`` is a ``_monotonic`` reading. The loop ends after the first
        committed batch that finishes past it, so a run that starts late still
        makes progress and a run never holds the caller far beyond the budget.
        """
        order = (
            pgsql.SQL(" ORDER BY {}").format(
                pgsql.Identifier(target.batch_order_column)
            )
            if target.batch_order_column
            else pgsql.SQL("")
        )
        query = pgsql.SQL(
            "DELETE FROM {tbl} AS removed WHERE ctid = ANY(ARRAY("
            "SELECT ctid FROM {tbl} WHERE {col} < NOW() - INTERVAL %s{order} LIMIT %s)) "
            "RETURNING to_jsonb(removed.*)::text"
        ).format(
            tbl=pgsql.Identifier(target.schema_name, target.table),
            col=pgsql.Identifier(target.column),
            order=order,
        )
        interval = f"{target.retention_days} days"
        total = batches = 0
        backlog = False
        try:
            while batches < target.max_batches:
                with conn.cursor() as cur:
                    cur.execute("SELECT set_config(%s, %s, true)", (TENANT_GUC, tenant))
                    cur.execute(query, [interval, target.batch_size])
                    n = int(cur.rowcount or 0)
                    removed = [str(row[0]) for row in cur.fetchall()]
                _archive_removed(archive, removed, n)
                conn.commit()
                batches += 1
                total += n
                backlog = n >= target.batch_size
                if not backlog:
                    break
                if deadline is not None and _monotonic() >= deadline:
                    break
        except Exception as exc:
            conn.rollback()
            return RetentionTableResult(
                table=target.qualified_name,
                rows_deleted=total,
                batches=batches,
                error=str(exc),
            )
        return RetentionTableResult(
            table=target.qualified_name,
            rows_deleted=total,
            batches=batches,
            backlog_remaining=backlog,
        )

    def _run_target(
        self,
        cur: Any,
        pgsql: Any,
        target: RetentionTarget,
        dry_run: bool,
        removed: list[str],
    ) -> RetentionTableResult:
        try:
            total = 0
            topic_col = target.topic_column
            if topic_col and target.never_store_topics:
                total += self._delete_never_store(
                    cur,
                    pgsql,
                    target,
                    topic_col,
                    target.never_store_topics,
                    dry_run,
                    removed,
                )
            if (
                topic_col
                and target.high_volume_topics
                and target.high_volume_retention_days > 0
            ):
                total += self._delete_aged(
                    cur,
                    pgsql,
                    target,
                    target.column,
                    target.high_volume_retention_days,
                    topic_col=topic_col,
                    topics=target.high_volume_topics,
                    dry_run=dry_run,
                    removed=removed,
                )
            total += self._delete_aged(
                cur,
                pgsql,
                target,
                target.column,
                target.retention_days,
                topic_col="",
                topics=(),
                dry_run=dry_run,
                removed=removed,
            )
            return RetentionTableResult(
                table=target.qualified_name,
                rows_deleted=total,
                estimated=dry_run,
            )
        except Exception as exc:
            return RetentionTableResult(
                table=target.qualified_name,
                rows_deleted=0,
                error=str(exc),
            )

    def _delete_never_store(
        self,
        cur: Any,
        pgsql: Any,
        target: RetentionTarget,
        topic_col: str,
        topics: tuple[str, ...],
        dry_run: bool,
        removed: list[str],
    ) -> int:
        table = pgsql.Identifier(target.schema_name, target.table)
        if dry_run:
            query = pgsql.SQL("SELECT COUNT(*) FROM {} WHERE {} = ANY(%s)").format(
                table,
                pgsql.Identifier(topic_col),
            )
            cur.execute(query, [list(topics)])
            (count,) = cur.fetchone()
            return int(count)
        query = pgsql.SQL(
            "DELETE FROM {} AS removed WHERE {} = ANY(%s) RETURNING to_jsonb(removed.*)::text"
        ).format(
            table,
            pgsql.Identifier(topic_col),
        )
        cur.execute(query, [list(topics)])
        return _taken(cur, removed)

    def _delete_aged(
        self,
        cur: Any,
        pgsql: Any,
        target: RetentionTarget,
        ts_col: str,
        retention_days: int,
        topic_col: str,
        topics: tuple[str, ...],
        dry_run: bool,
        removed: list[str],
    ) -> int:
        interval = f"{retention_days} days"
        table = pgsql.Identifier(target.schema_name, target.table)
        if topic_col and topics:
            if dry_run:
                query = pgsql.SQL(
                    "SELECT COUNT(*) FROM {} WHERE {} < NOW() - INTERVAL %s AND {} = ANY(%s)"
                ).format(
                    table,
                    pgsql.Identifier(ts_col),
                    pgsql.Identifier(topic_col),
                )
                cur.execute(query, [interval, list(topics)])
                (count,) = cur.fetchone()
                return int(count)
            query = pgsql.SQL(
                "DELETE FROM {} AS removed WHERE {} < NOW() - INTERVAL %s AND {} = ANY(%s) "
                "RETURNING to_jsonb(removed.*)::text"
            ).format(
                table,
                pgsql.Identifier(ts_col),
                pgsql.Identifier(topic_col),
            )
            cur.execute(query, [interval, list(topics)])
            return _taken(cur, removed)
        if dry_run:
            query = pgsql.SQL(
                "SELECT COUNT(*) FROM {} WHERE {} < NOW() - INTERVAL %s"
            ).format(
                table,
                pgsql.Identifier(ts_col),
            )
            cur.execute(query, [interval])
            (count,) = cur.fetchone()
            return int(count)
        query = pgsql.SQL(
            "DELETE FROM {} AS removed WHERE {} < NOW() - INTERVAL %s RETURNING to_jsonb(removed.*)::text"
        ).format(
            table,
            pgsql.Identifier(ts_col),
        )
        cur.execute(query, [interval])
        return _taken(cur, removed)


def _taken(cur: Any, removed: list[str]) -> int:
    """Add the rows the last delete returned to ``removed``; return how many it removed."""
    count = int(cur.rowcount or 0)
    removed.extend(str(row[0]) for row in cur.fetchall())
    return count


def _archive_removed(
    archive: RemovedRowsArchive, removed: list[str], count: int
) -> None:
    """Keep every removed row, or refuse the removal."""
    if len(removed) != count:
        raise ArchiveRefusedError(
            f"the delete returned {len(removed)} rows of the {count} it removed"
        )
    archive.keep(removed)


class ProtocolAlarmPublisher(Protocol):
    def publish(
        self,
        *,
        topic: str,
        event_type: str,
        payload: Mapping[str, object],
        event_id: str,
        correlation_id: str | None = None,
        partition_key: str | None = None,
    ) -> bool: ...


def failed_entries(result: RetentionCleanupResult) -> list[dict[str, str]]:
    """Each table, file or cache-tree entry that failed or was kept as archive_unavailable, by name and status."""
    items: list[FileRetentionItemResult | CacheTreeItemResult] = []
    items.extend(result.files.items if result.files else [])
    items.extend(result.cache_trees.items if result.cache_trees else [])
    grown = [
        {"name": g.table, "status": "error" if g.error else "grown_past_limit"}
        for g in result.grown
    ]
    return (
        [{"name": t.table, "status": "error"} for t in result.tables if t.error]
        + grown
        + [
            {"name": item.name, "status": item.status}
            for item in items
            if item.status in {"error", "archive_unavailable"}
        ]
    )


def raise_alarm(
    result: RetentionCleanupResult, publisher: ProtocolAlarmPublisher
) -> bool:
    """Put an errored run on the contract's terminal event topic; a refused delivery is said on stderr, never swallowed."""
    entries = failed_entries(result)
    sys.stderr.write(
        "FAILED retention cleanup: "
        + (", ".join(f"{e['name']}={e['status']}" for e in entries) or result.message)
        + "\n"
    )
    try:
        delivered = publisher.publish(
            topic=terminal_event_topic(),
            event_type="retention_cleanup_failed",
            payload={
                "status": result.status.value,
                "message": result.message,
                "failed_entries": entries,
            },
            event_id=str(uuid.uuid4()),
        )
    except (OSError, ValueError, yaml.YAMLError) as exc:
        sys.stderr.write(f"ALARM-UNDELIVERED {type(exc).__name__}: {exc}\n")
        return False
    if not delivered:
        sys.stderr.write("ALARM-UNDELIVERED the bus refused the failure event\n")
    return delivered
