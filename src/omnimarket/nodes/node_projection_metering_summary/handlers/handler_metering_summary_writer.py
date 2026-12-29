# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Rule-7a writer: scope the Postgres pool to each runtime dispatch."""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import Awaitable, Callable, Collection, Sequence
from datetime import UTC, datetime
from functools import cache, lru_cache
from pathlib import Path
from typing import Any

import yaml

from omnimarket.handlers import model_catalog
from omnimarket.handlers.routing import byok_provider_backends
from omnimarket.handlers.savings_priced_models_fill import (
    FILL_PAIRS_SQL,
    HELD_PAIRS_SQL,
    TENANT_PAIRS_SQL,
    VISIBLE_PAIRS_SQL,
    refresh_shared_priced_models,
)
from omnimarket.models.model_metering_summary_refresh_requested import (
    EnumMeteringRefreshReason,
    ModelMeteringSummaryRefreshRequested,
)
from omnimarket.models.model_projection_request import ModelProjectionRequest
from omnimarket.nodes.node_projection_metering_summary import (
    ModelMeteringSummaryFoldRequest,
    ModelMeteringSummaryRow,
)
from omnimarket.nodes.node_projection_metering_summary.handlers.handler_metering_summary_store_refresh import (
    ProtocolMeteringStoreReads,
)
from omnimarket.nodes.node_projection_metering_summary.handlers.handler_projection_metering_summary import (
    HandlerProjectionMeteringSummary,
)
from omnimarket.nodes.node_projection_metering_summary.metering_incremental_refresh import (
    refresh_incrementally,
)
from omnimarket.nodes.node_projection_metering_summary.metering_refresh_coalescer import (
    MeteringRefreshCoalescer,
    coalesce_interval_from_overlay,
)
from omnimarket.nodes.node_projection_metering_summary.models.model_metering_refresh_coalesce import (
    ModelMeteringRefreshCoalesceStats,
)
from omnimarket.projection.protocol_database import ProtocolProjectionDatabaseSync
from omnimarket.projection.runner import (
    BaseProjectionRunner,
    MessageMeta,
)
from omnimarket.projection.tenant_isolation import resolve_write_tenant

logger = logging.getLogger(__name__)

_CONTRACT_PATH = Path(__file__).parent.parent / "contract.yaml"
# OMN-27474: refreshes run on more than one thread (one event loop per message),
# so the late-tenant marks are read and changed under one lock.
_LATE_LOCK = threading.Lock()
CONFLICT_KEY = "tenant_id,window_kind,window_start,baseline_model"
_COLUMNS = tuple(ModelMeteringSummaryRow.model_fields)
_UPSERT = (
    f"INSERT INTO public.metering_summary ({', '.join(_COLUMNS)}) "
    f"VALUES ({', '.join(f'${i}' for i in range(1, len(_COLUMNS) + 1))}) "
    f"ON CONFLICT ({CONFLICT_KEY}) DO UPDATE SET "
    + ", ".join(
        f"{col} = EXCLUDED.{col}"
        for col in _COLUMNS
        if col not in CONFLICT_KEY.split(",")
    )
)


@lru_cache(maxsize=1)
def store_refresh_command_topic() -> str:
    """The store refresh command topic, as the node's contract names it."""
    contract = yaml.safe_load(_CONTRACT_PATH.read_text(encoding="utf-8"))
    topic = str(contract["config"]["metering_summary"]["store_refresh_command_topic"])
    if topic not in contract["event_bus"]["subscribe_topics"]:
        raise ValueError(f"{_CONTRACT_PATH} names {topic!r} but does not subscribe it")
    return topic


@lru_cache(maxsize=1)
def coalesce_default_seconds() -> int:
    """The refresh spacing a deployment with no overlay runs at, as the contract names it."""
    contract = yaml.safe_load(_CONTRACT_PATH.read_text(encoding="utf-8"))
    return int(
        contract["config"]["metering_summary"]["refresh_coalesce"][
            "default_min_interval_seconds"
        ]
    )


@lru_cache(maxsize=1)
def full_rebuild_reasons() -> frozenset[EnumMeteringRefreshReason]:
    """The refresh reasons that fold every stored run, as the contract names them (OMN-21288)."""
    contract = yaml.safe_load(_CONTRACT_PATH.read_text(encoding="utf-8"))
    return frozenset(
        EnumMeteringRefreshReason(reason)
        for reason in contract["config"]["metering_summary"]["incremental_refresh"][
            "full_rebuild_reasons"
        ]
    )


@lru_cache(maxsize=1)
def fold_chunk_records() -> int:
    """How many runs one worker-thread step of a refresh folds, as the contract names it (OMN-21288)."""
    contract = yaml.safe_load(_CONTRACT_PATH.read_text(encoding="utf-8"))
    return int(
        contract["config"]["metering_summary"]["incremental_refresh"][
            "fold_chunk_records"
        ]
    )


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _coalesce_cells(stats: ModelMeteringRefreshCoalesceStats) -> dict[str, Any]:
    """The coalescer's counts as result cells: the visible half of 'never a silent skip'."""
    return {
        "refresh_runs_total": stats.runs,
        "refresh_coalesced_total": stats.coalesced,
        "refresh_pending_tenants": sorted(stats.pending),
    }


def store_rows(
    db: ProtocolProjectionDatabaseSync, rows: Sequence[ModelMeteringSummaryRow]
) -> None:
    """Replace snapshots through the existing store-neutral upsert boundary."""
    for row in rows:
        db.upsert("metering_summary", CONFLICT_KEY, row.model_dump(mode="json"))


class MeteringSummaryProjectionWriter(BaseProjectionRunner):
    """Accept a full snapshot request, fold it, and replace its stored rows."""

    onex_runtime_inprocess_dispatch = True
    # OMN-24492: class-level so a writer built without __init__ (the runtime's
    # in-process path and the existing tests do) still reads as "no coalescer yet".
    _coalescer: MeteringRefreshCoalescer | None = None
    _coalescer_lock = threading.Lock()
    _clock: Callable[[], datetime] | None = None
    # OMN-21288: where the CPU-bound steps of a refresh run. None reads as a
    # worker thread (asyncio.to_thread), so the loop awaiting the refresh keeps serving.
    _run_blocking: Callable[..., Awaitable[Any]] | None = None

    def __init__(
        self,
        contract_path: Path | None = None,
        *,
        coalescer: MeteringRefreshCoalescer | None = None,
        clock: Callable[[], datetime] | None = None,
        run_blocking: Callable[..., Awaitable[Any]] | None = None,
    ) -> None:
        super().__init__()
        path = contract_path or _CONTRACT_PATH
        self._contract: dict[str, Any] = yaml.safe_load(path.read_text())
        self._coalescer = coalescer
        if clock is not None:
            self._clock = clock
        if run_blocking is not None:
            self._run_blocking = run_blocking

    async def _blocking(self, fn: Callable[..., Any], *args: Any) -> Any:
        """Run CPU-bound ``fn`` off the loop (OMN-21288)."""
        return await (self._run_blocking or asyncio.to_thread)(fn, *args)

    @property
    def coalescer(self) -> MeteringRefreshCoalescer:
        """OMN-24492: the one coalescer of this writer, its spacing read once from the overlay.

        Built on the first refresh, not at construction, so a broken overlay refuses
        the refresh that needs it and never the contract load. No overlay reads as the
        contract's default (0: every refresh runs, as before).
        """
        with self._coalescer_lock:
            if self._coalescer is None:
                self._coalescer = MeteringRefreshCoalescer(
                    coalesce_interval_from_overlay(coalesce_default_seconds())
                )
            return self._coalescer

    @property
    def subscribe_topics(self) -> list[str]:
        return list(self._contract["event_bus"]["subscribe_topics"])

    @property
    def topics(self) -> list[str]:
        return self.subscribe_topics

    @property
    def poison_dlq_topics(self) -> list[str]:
        return list(self._contract["event_bus"]["dlq_topics"])

    @property
    def store_refresh_topic(self) -> str:
        """OMN-17427: the command that names tenants and days, not runs."""
        return store_refresh_command_topic()

    def _is_store_refresh(self, topic: object, data: dict[str, Any]) -> bool:
        if isinstance(topic, str) and topic:
            return topic == self.store_refresh_topic
        # An in-process dispatch without the envelope's topic: the two commands
        # share no required field, so the shape names the command.
        return "refresh_id" in data and "records" not in data

    def project_request(self, request: ModelProjectionRequest) -> dict[str, Any]:
        # The in-process dispatch hands the handler the envelope's own context
        # beside the payload, and the set it adds is not closed: on the dev lane
        # it also carried `_db`, `_event_type`, `_envelope_id` and
        # `_envelope_timestamp`, which both command models forbid, so every
        # scheduled refresh was validated into the DLQ and metering_summary
        # stayed empty while delegation_events grew (OMN-17427). Neither model
        # declares a field starting with an underscore -- pydantic cannot -- so
        # the prefix, not a name list, is what separates context from payload.
        data = {
            k: v
            for k, v in request.payload.items()
            if k not in {"_topic", "_partition", "_offset", "_fallback_id"}
            and not k.startswith("_")
        }
        if self._is_store_refresh(request.topic, data):
            refresh = ModelMeteringSummaryRefreshRequested.model_validate(data)
            return asyncio.run(self._refresh_one_message(refresh))
        fold_request = ModelMeteringSummaryFoldRequest.model_validate(data)
        return asyncio.run(self._project_one_message(fold_request))

    async def _project_one_message(
        self, request: ModelMeteringSummaryFoldRequest
    ) -> dict[str, Any]:
        await self.db.connect()
        try:
            return await self._project(request)
        finally:
            await self.db.close()

    async def _refresh_one_message(
        self, request: ModelMeteringSummaryRefreshRequested
    ) -> dict[str, Any]:
        await self.db.connect()
        try:
            return await self._refresh(request)
        finally:
            await self.db.close()

    async def project_event(
        self, topic: str, data: dict[str, Any], meta: MessageMeta
    ) -> bool:
        if self._is_store_refresh(topic, data):
            await self._refresh(
                ModelMeteringSummaryRefreshRequested.model_validate(data)
            )
            return True
        await self._project(ModelMeteringSummaryFoldRequest.model_validate(data))
        return True

    def _reads_for(self, table: str) -> ProtocolMeteringStoreReads:
        return self.db_for(table, operation="read")

    def _late_marks(self) -> dict[str, int]:
        """OMN-27474: tenant -> mark count for the tenants whose terminal refresh
        ran before its run was stored. The caller holds ``_LATE_LOCK``."""
        late: dict[str, int] | None = getattr(self, "_late", None)
        if late is None:
            late = {}
            self._late = late
        return late

    def _late_snapshot(self) -> dict[str, int]:
        with _LATE_LOCK:
            return dict(self._late_marks())

    def _mark_late(self, tenants: Sequence[str] | tuple[str, ...]) -> None:
        with _LATE_LOCK:
            late = self._late_marks()
            for tenant in tenants:
                late[tenant] = late.get(tenant, 0) + 1

    def _settle_late(self, before: dict[str, int], settled: set[str]) -> None:
        """Drop each settled tenant unless it was marked again while the refresh ran."""
        with _LATE_LOCK:
            late = self._late_marks()
            for tenant in settled:
                if tenant in late and late[tenant] == before.get(tenant):
                    del late[tenant]

    async def _refresh(
        self, request: ModelMeteringSummaryRefreshRequested
    ) -> dict[str, Any]:
        """OMN-24492: run the refresh the coalescer admits, or count the one it holds back.

        Every refresh refolds every stored run of its tenant, so a burst of delegation
        terminals spent one fold each. A held-back refresh is never dropped silently: its
        days join the tenant's pending set, the next run carries them, and the held-back
        count and the tenants still pending ride in the result and the log.
        """
        coalescer = self.coalescer
        decision = coalescer.admit(request, (self._clock or _utc_now)())
        if decision.request is None:
            stats = coalescer.stats()
            logger.info(
                "metering refresh %s coalesced (%d held back in all, %d run); "
                "pending tenants: %s",
                request.refresh_id,
                stats.coalesced,
                stats.runs,
                sorted(stats.pending),
            )
            # OMN-27474: a held-back terminal's tenant is late too, so a whole
            # refresh on a lane that cannot list its tenants still folds it.
            if request.reason is EnumMeteringRefreshReason.DELEGATION_TERMINAL:
                self._mark_late(request.tenant_ids or ())
            return {
                "refresh_id": request.refresh_id,
                "reason": request.reason.value,
                "refresh_coalesced": True,
                "rows_upserted": 0,
                **_coalesce_cells(stats),
            }
        try:
            # OMN-26444: the shared savings view prices runs from this table, so
            # it is refilled from the manifest before any run is read. The table
            # is not a db_io declaration of this contract: the topology grants
            # are derived from the contract set omnibase_infra pins, so a new
            # declaration here fails auto-wiring until that pin carries it. The
            # fill runs on the writer's own adapter, the same tenant_projection_writer
            # principal migration 102 grants on the table. A failed fill is
            # logged and the refresh goes on, as on the fold path (_project):
            # the view then reads the last filled table, and the metering
            # summary never stalls on it (review of omnimarket#6629).
            try:
                await refresh_shared_priced_models(self.db_for("metering_summary"))
            except Exception:
                logger.error(
                    "metering refresh %s: refresh_shared_priced_models failed; "
                    "refresh proceeds without the fill",
                    request.refresh_id,
                    exc_info=True,
                )
            before = self._late_snapshot()
            tried_late = (
                frozenset(before)
                if decision.request.tenant_ids is None
                else frozenset()
            )
            await self._fill_priced_pairs(decision.request.tenant_ids, tried_late)
            result = await refresh_incrementally(
                decision.request,
                reads_for=self._reads_for,
                store_rows=self._store_rows,
                run_blocking=self._blocking,
                full_rebuild_reasons=full_rebuild_reasons(),
                chunk_records=fold_chunk_records(),
                late_tenants=tried_late,
            )
        except BaseException:
            coalescer.rollback(decision)
            raise
        coalescer.complete(decision)
        # OMN-27474: a terminal refresh that folded nothing ran before its run was
        # stored; the next whole refresh folds that tenant once more. A late tenant
        # is tried at one whole refresh only, so a run that never stores a row
        # costs one more read, not one every interval.
        self._settle_late(
            before, set(tried_late) | set(result.get("tenants_refreshed", ()))
        )
        if decision.request.reason is EnumMeteringRefreshReason.DELEGATION_TERMINAL:
            self._mark_late(
                [
                    *result.get("tenants_unchanged", ()),
                    *result.get("tenants_without_runs", ()),
                ]
            )
        stats = coalescer.stats()
        logger.info(
            "metering refresh %s ran (%d run, %d held back in all); pending tenants: %s",
            request.refresh_id,
            stats.runs,
            stats.coalesced,
            sorted(stats.pending),
        )
        return {**result, "refresh_coalesced": False, **_coalesce_cells(stats)}

    async def _fill_priced_pairs(
        self, tenants: Collection[str] | None, late_tenants: Collection[str] = ()
    ) -> None:
        """OMN-27499: price the BYOK pairs the tenants' stored runs name, for the shared savings view.

        As with the priced models, a failed fill is logged and the refresh goes on:
        the view then reads the pairs last filled.
        """
        try:
            await self._refresh_priced_pairs(tenants, late_tenants)
        except Exception:
            logger.error(
                "the BYOK pair fill failed; the metering summary proceeds without it",
                exc_info=True,
            )

    async def _refresh_priced_pairs(
        self, tenants: Collection[str] | None, late_tenants: Collection[str]
    ) -> None:
        """Price the pairs held and the pairs the tenants' runs name, and store what changed.

        Every held pair is priced again, whichever tenant named it, so a withdrawn
        price is dropped. When models.dev cannot be read, a held pair with no price
        is kept and logged. No pair is stored without a price.
        """
        db = self.db_for("metering_summary")
        held: dict[tuple[str, str], bool] = {
            (row["backend_id"], row["model_key"]): row["free"]
            for row in await db.execute(HELD_PAIRS_SQL)
        }
        pairs = held.keys() | await self._named_pairs(tenants, late_tenants)
        if not pairs:
            return
        priced, models_dev_readable = await self._blocking(self._price_pairs, pairs)
        unpriced = sorted(held.keys() - priced.keys())
        if unpriced and not models_dev_readable:
            logger.warning(
                "models.dev could not be read; %d BYOK pair(s) keep the price held: %s",
                len(unpriced),
                unpriced,
            )
            unpriced = []
        # Sorted, so the upserts of two fills lock in one order. Two fills that read
        # different prices can still deadlock: each deletes a pair the other upserts.
        # Postgres ends one; _fill_priced_pairs logs it and the refresh goes on.
        changed = sorted(p for p, free in priced.items() if held.get(p) != free)
        if changed or unpriced:
            await db.execute(
                FILL_PAIRS_SQL,
                [backend_id for backend_id, _ in changed],
                [model for _, model in changed],
                [priced[pair] for pair in changed],
                [backend_id for backend_id, _ in unpriced],
                [model for _, model in unpriced],
            )

    async def _named_pairs(
        self, tenants: Collection[str] | None, late_tenants: Collection[str]
    ) -> set[tuple[str, str]]:
        """The pairs the refresh's tenants name, each tenant read under its own row-level security.

        With no tenant named, the runs visible without one, as the refresh lists its
        tenants, and the late tenants. A lane whose policy refuses the read with no
        tenant still reads the others.
        """
        catalogue = byok_provider_backends.load_byok_plan_catalog()
        backends = sorted({backend.backend_id for backend in catalogue.values()})
        reads = self._reads_for("delegation_events")
        scopes: list[str | None] = [None] if tenants is None else []
        scopes += sorted({*(tenants or ()), *late_tenants})
        named: set[tuple[str, str]] = set()
        for tenant in scopes:
            try:
                rows = (
                    await reads.execute(VISIBLE_PAIRS_SQL, backends)
                    if tenant is None
                    else await reads.execute(
                        TENANT_PAIRS_SQL, backends, tenant, tenant=tenant
                    )
                )
            except Exception:
                logger.warning(
                    "the BYOK pairs of %s could not be read; its new pairs stay "
                    "unpriced in the savings view until a fill reads them",
                    tenant or "the visible runs",
                    exc_info=True,
                )
                continue
            named.update((row["backend_id"], row["model_key"]) for row in rows)
        return named

    @staticmethod
    def _price_pairs(
        pairs: Collection[tuple[str, str]],
    ) -> tuple[dict[tuple[str, str], bool], bool]:
        """Each priced pair and whether its price is zero, and whether models.dev could be read.

        The lookup is the one priced_spend uses for a run whose model the manifest
        does not name. models.dev is read at most once, and only for a pair neither
        the catalogue nor the registry prices; not needing it counts as readable.
        """

        @cache
        def index() -> model_catalog.ModelsDevIndex:
            return model_catalog.pricing_models_dev_index()

        priced: dict[tuple[str, str], bool] = {}
        for backend_id, model in pairs:
            backend = byok_provider_backends.resolve_byok_backend_by_id(backend_id)
            if backend is None:
                continue
            found = byok_provider_backends.byok_model_price_with_source(
                backend_id,
                backend.endpoint_url,
                model,
                models_dev_price=lambda provider, name: (
                    model_catalog.models_dev_price_with_read_time(
                        provider, name, index()
                    )
                ),
            )
            if found is not None:
                price_in, price_out = found[0]
                priced[backend_id, model] = price_in == 0 and price_out == 0
        readable = index.cache_info().currsize == 0 or bool(index().models)
        return priced, readable

    async def _project(
        self, request: ModelMeteringSummaryFoldRequest
    ) -> dict[str, Any]:
        # OMN-26444 ruling (a): a fold that carries runs refills the shared
        # priced models before folding them. A fold with no run reads none, so
        # it sends no tenantless statement to the store. A failed fill is
        # logged and the fold stores the same rows it would have stored.
        if request.records:
            try:
                await refresh_shared_priced_models(self.db_for("metering_summary"))
            except Exception:
                logger.error(
                    "fold %s/%s: refresh_shared_priced_models failed; "
                    "fold proceeds without the fill",
                    request.tenant_id,
                    request.baseline_model,
                    exc_info=True,
                )
            await self._fill_priced_pairs((request.tenant_id,))
        result = await self._blocking(
            HandlerProjectionMeteringSummary().handle, request
        )
        count = await self._store_rows(result.rows)
        return {
            "rows_upserted": count,
            "tenant_id": request.tenant_id,
            "baseline_model": request.baseline_model,
        }

    async def _store_rows(self, rows: Sequence[ModelMeteringSummaryRow]) -> int:
        """Upsert each tenant's rows in one transaction; the count of rows stored.

        OMN-28338: the all row is the point the next refresh continues from, so it
        must not be stored unless the day rows are. A failure leaves none of the
        tenant's rows, and the redelivered command folds the same runs again.
        """
        by_tenant: dict[str, list[tuple[str, tuple[Any, ...]]]] = {}
        for row in rows:
            values = row.model_dump(mode="json")
            by_tenant.setdefault(values["tenant_id"], []).append(
                (_UPSERT, tuple(values[col] for col in _COLUMNS))
            )
        count = 0
        for tenant_id, statements in by_tenant.items():
            # OMN-19513: the upsert names tenant_id, so the adapter refuses it
            # without the rows' own tenant (OMN-15919). Unbound, every refresh
            # on the dev lane raised after folding, was redelivered, and, with
            # no `all` row ever stored, refolded every day of the tenant's runs
            # again: that loop held the main runtime's GIL ~70% of wall time
            # and starved every other projection on it, the hook-event
            # projection first (py-spy on the dev runtime, 2026-10-22T03:25Z).
            await self.db_for("metering_summary").execute_in_transaction(
                statements,
                tenant=resolve_write_tenant(tenant_id, table="metering_summary"),
            )
            count += len(statements)
        return count
