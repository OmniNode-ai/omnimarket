# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Rule-7a effect writer of the delegation capability map (OMN-20169).

An ended code job (OMN-28279) is one row under the house tenant, keyed by its
correlation id, and the writer answers with the counts of its model and band.

A map-run event is folded in process by the pure capability map compute and
each cell is upserted into ``delegation_capability_cells`` under the run's
tenant, keyed by map run, model, backend, configuration, class and band. A
redelivered run carries the same ``observed_at`` and writes no row; that row is
counted as refused by the ordering guard, so a non-empty run never reports
zero rows handled.
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any
from uuid import UUID

import yaml

from omnimarket.handlers.runtime_delivery_host import SHUTDOWN_TIMEOUT_S
from omnimarket.models.delegation_capability_map.model_capability_map_run_recorded import (
    ModelCapabilityMapRunRecorded,
)
from omnimarket.models.model_code_job_event import ModelCodeJobEnded
from omnimarket.models.model_projection_request import ModelProjectionRequest
from omnimarket.nodes.contract_topics import code_job_topic
from omnimarket.nodes.node_projection_delegation_capability_map.handlers.code_job_count import (
    COUNT_CODE_JOBS,
    INSERT_CODE_JOB,
    SELECT_CODE_JOB,
    code_job_size_band,
    contradiction,
    differs_from_stored,
    served_model,
)
from omnimarket.nodes.node_projection_delegation_capability_map.handlers.handler_projection_delegation_capability_map import (
    HandlerProjectionDelegationCapabilityMap,
)
from omnimarket.projection.discovery import load_projection_exposures_from_contract
from omnimarket.projection.models import ProjectionTableConfig
from omnimarket.projection.runner import (
    BaseProjectionRunner,
    MessageMeta,
)
from omnimarket.projection.tenant_registry_resolution import (
    async_house_tenant_write_uuid,
)

logger = logging.getLogger(__name__)

_UPSERT_CELL = """
    INSERT INTO public.delegation_capability_cells (
        tenant_id, map_run_id, model_key, backend_id, configuration_id,
        task_class, size_band, configuration_parameters, n, passes, pass_rate,
        wilson_low, wilson_high, decision_lower_bound, floor, required_n,
        verdict, observed_at
    )
    VALUES ($1, $2, $3, $4, $5, $6, $7, $8::jsonb, $9, $10, $11, $12, $13, $14,
            $15, $16, $17, $18)
    ON CONFLICT (tenant_id, map_run_id, model_key, backend_id, configuration_id,
                 task_class, size_band)
    DO UPDATE SET
        configuration_parameters = EXCLUDED.configuration_parameters,
        n = EXCLUDED.n,
        passes = EXCLUDED.passes,
        pass_rate = EXCLUDED.pass_rate,
        wilson_low = EXCLUDED.wilson_low,
        wilson_high = EXCLUDED.wilson_high,
        decision_lower_bound = EXCLUDED.decision_lower_bound,
        floor = EXCLUDED.floor,
        required_n = EXCLUDED.required_n,
        verdict = EXCLUDED.verdict,
        observed_at = EXCLUDED.observed_at
    WHERE public.delegation_capability_cells.observed_at < EXCLUDED.observed_at
    RETURNING map_run_id
"""


class HandlerDelegationCapabilityMapWriter(BaseProjectionRunner):
    """One loop and pool per dispatch; a declined row counts as handled."""

    onex_runtime_inprocess_dispatch = True

    def __init__(self, contract_path: Path | None = None) -> None:
        super().__init__()
        path = contract_path or Path(__file__).parent.parent / "contract.yaml"
        self._contract: dict[str, Any] = yaml.safe_load(path.read_text())
        self._derive = HandlerProjectionDelegationCapabilityMap()
        self._code_jobs_exposure: ProjectionTableConfig | None = next(
            (
                exposure
                for exposure in load_projection_exposures_from_contract(
                    self._contract, str(self._contract["name"]), path
                )
                if exposure.table == "delegation_capability_code_jobs"
            ),
            None,
        )

    @property
    def subscribe_topics(self) -> list[str]:
        return list(self._contract["event_bus"]["subscribe_topics"])

    @property
    def topics(self) -> list[str]:
        return self.subscribe_topics

    def project_request(self, request: ModelProjectionRequest) -> dict[str, Any]:
        # The runtime's bookkeeping keys, its synchronous ``_db`` adapter among
        # them, are not part of the run record. This runner owns the
        # tenant-scoped async pool, connected inside the dispatch loop below.
        data = request.record_payload()
        meta = request.message_meta(request.topic_or(self.subscribe_topics[0]))
        return asyncio.run(self._project_one_message(data, meta))

    async def _project_one_message(
        self, data: dict[str, Any], meta: MessageMeta
    ) -> dict[str, Any]:
        try:
            await self.db.connect()
            return await self._project_event(data, meta)
        finally:
            await self._release_transports()

    async def _release_transports(self) -> None:
        """Close the pool and stop the producer this delivery's event loop built.

        Every delivery runs on a loop of its own and a Kafka producer belongs to
        the loop that started it, so one kept for the next delivery never
        completes a send there. A release that fails or outlasts the bound is
        logged and dropped: the delivery's own result or error is what is told.
        """
        for stage, release in (
            ("close", self.db.close),
            ("stop_producer", self._stop_producer),
        ):
            try:
                await asyncio.wait_for(release(), SHUTDOWN_TIMEOUT_S)
            except Exception as exc:
                logger.warning("capability map release %s failed: %r", stage, exc)
        self._producer = None

    async def project_event(
        self, topic: str, data: dict[str, Any], meta: MessageMeta
    ) -> bool:
        await self._project_event(data, meta)
        return True

    async def _project_event(
        self, data: dict[str, Any], meta: MessageMeta
    ) -> dict[str, Any]:
        if meta.topic == code_job_topic("ended"):
            return await self._count_code_job(data, meta)
        run = ModelCapabilityMapRunRecorded.model_validate(data)
        result = self._derive.handle(run)
        upserted = refused = 0
        for cell in result.cells:
            returned = await self.db.execute(
                _UPSERT_CELL,
                cell.tenant_id,
                cell.map_run_id,
                cell.model_key,
                cell.backend_id,
                cell.configuration_id,
                cell.task_class,
                cell.size_band.value,
                cell.configuration_parameters.model_dump_json(),
                cell.n,
                cell.passes,
                cell.pass_rate,
                cell.wilson_low,
                cell.wilson_high,
                cell.decision_lower_bound,
                cell.floor,
                cell.required_n,
                cell.verdict.value,
                run.observed_at,
                tenant=str(cell.tenant_id),
            )
            upserted += int(bool(returned))
            refused += int(not returned)
        return {
            "rows_handled": upserted + refused,
            "rows_upserted": upserted,
            "rows_refused_by_ordering_guard": refused,
            "map_run_id": run.map_run_id,
            "cells": len(result.cells),
            "folded_rows": result.folded_row_count,
            "line_not_configured": result.line_not_configured,
            "inadmissible": {
                entry.reason.value: entry.count for entry in result.inadmissible
            },
        }

    async def _count_code_job(
        self, data: dict[str, Any], meta: MessageMeta
    ) -> dict[str, Any]:
        event = ModelCodeJobEnded.model_validate(data)
        refusal = contradiction(event)
        if refusal is not None:
            logger.warning(
                "refused code job %s: contradicting event, %s",
                event.correlation_id,
                refusal,
            )
            return {
                "rows_handled": 1,
                "rows_upserted": 0,
                "rows_refused_as_contradicting": 1,
                "correlation_id": event.correlation_id,
                "refusal": refusal,
            }
        tenant = await async_house_tenant_write_uuid(
            self.db, table="delegation_capability_code_jobs"
        )
        model_key = served_model(event)
        band = code_job_size_band(event.size_of_work)
        final_tests = event.final_tests.value if event.final_tests else None
        inserted = await self.db.execute(
            INSERT_CODE_JOB,
            UUID(tenant),
            event.correlation_id,
            model_key,
            event.backend_id,
            band,
            event.end.value,
            event.status.value,
            event.size_of_work,
            None if event.limit_used == "unknown" else event.limit_used,
            event.number_of_parts,
            event.observed_at,
            final_tests,
            tenant=tenant,
        )
        conflict: list[str] = []
        if inserted:
            if self._code_jobs_exposure is not None:
                await self.publish_snapshot_delta(
                    self._code_jobs_exposure,
                    op="upsert",
                    row={
                        "tenant_id": tenant,
                        "correlation_id": event.correlation_id,
                        "model_key": model_key,
                        "backend_id": event.backend_id,
                        "size_band": band,
                        "outcome": event.end.value,
                        "final_tests": final_tests,
                        "observed_at": event.observed_at.isoformat(),
                    },
                    source_event_id=meta.fallback_id,
                    source_topic=meta.topic,
                    source_partition=meta.partition,
                    source_offset=meta.offset,
                    tenant_id=tenant,
                )
        else:
            (stored,) = await self.db.execute(
                SELECT_CODE_JOB, UUID(tenant), event.correlation_id, tenant=tenant
            )
            conflict = differs_from_stored(stored, event)
            # The first row stays, so its model and band are the ones counted.
            model_key, band = stored["model_key"], stored["size_band"]
            if conflict:
                logger.warning(
                    "conflicting_end for code job %s: %s differ; the stored row stays",
                    event.correlation_id,
                    ", ".join(conflict),
                )
        (counts,) = await self.db.execute(
            COUNT_CODE_JOBS, UUID(tenant), model_key, band, tenant=tenant
        )
        result: dict[str, Any] = {
            "rows_handled": 1,
            "rows_upserted": int(bool(inserted)),
            "rows_refused_by_ordering_guard": int(not inserted),
            "model_key": model_key,
            "size_band": band,
            "counts": dict(counts),
        }
        if conflict:
            result["conflicting_end"] = event.correlation_id
            result["differing"] = conflict
        return result
