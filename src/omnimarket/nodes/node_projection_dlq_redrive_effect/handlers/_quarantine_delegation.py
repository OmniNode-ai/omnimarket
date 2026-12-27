# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The quarantine replay's boundary for the delegation projection.

A delegation terminal is written by the writer the redrive already uses, so it
gets the row and the budget drawdown the live delivery would have given it. A
run whose row already holds a terminal, with its drawdown where the tier has a
cap, is left alone: writing it again would restamp the row.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import yaml
from omnibase_infra.runtime.boundary_failure_terminal import (
    ModelBoundaryFailureTerminal,
)
from pydantic import ValidationError

from omnimarket.models.model_message_meta import MessageMeta
from omnimarket.nodes.node_projection_dlq_redrive_effect.handlers._delegation_boundary import (
    DelegationRedriveBoundary,
)
from omnimarket.nodes.node_projection_dlq_redrive_effect.models import (
    ModelQuarantineCandidate,
)
from omnimarket.pricing import resolve_tier_cost
from omnimarket.projection.runner import deterministic_correlation_id
from omnimarket.projection.tenant_isolation import resolve_write_tenant
from omnimarket.projection.tenant_registry_resolution import (
    TenantRegistryResolutionError,
    async_resolve_write_tenant_uuid,
)

_NODES = Path(__file__).resolve().parents[2]
_EVENTS = "delegation_events"
_APPLIED = "delegation_budget_applied_events"


def _tenant_of(table: str, declared: str, scope: str) -> str:
    """The writer files a drawdown under the tenant the record declares, and the
    row under the tenant the registry resolves it to."""
    return (declared or scope) if table == _APPLIED else scope


class DelegationQuarantineProjection:
    def __init__(
        self,
        spec: Mapping[str, Any],
        *,
        boundary: Callable[[], DelegationRedriveBoundary] = DelegationRedriveBoundary,
    ) -> None:
        contract = yaml.safe_load(
            (_NODES / spec["node"] / "contract.yaml").read_text(encoding="utf-8")
        )
        schemas = {t["name"]: t["schema"] for t in contract["db_io"]["db_tables"]}
        self._tables = {
            name: f"{schemas[name]}.{name}" for name in spec["count_tables"]
        }
        self._boundary = boundary

    def candidate(
        self, topic: str, data: dict[str, Any]
    ) -> ModelQuarantineCandidate | None:
        try:
            ModelBoundaryFailureTerminal.model_validate(data)
        except ValidationError:
            pass
        else:  # the runtime's own failure notice, which the writer declines
            return None
        correlation_id = data.get("correlation_id")
        if not correlation_id:
            raise ValueError("no correlation_id")
        return ModelQuarantineCandidate(
            identity=(str(data.get("tenant_id") or ""), str(correlation_id)),
            topic=topic,
            data=data,
        )

    async def count_present(
        self, candidates: list[ModelQuarantineCandidate]
    ) -> dict[str, int]:
        by_tenant: dict[str, list[str]] = {}
        for candidate in candidates:
            tenant, correlation_id = candidate.identity
            by_tenant.setdefault(tenant, []).append(correlation_id)
        counts = dict.fromkeys(self._tables, 0)
        boundary = self._boundary()
        try:
            for tenant, ids in by_tenant.items():
                scope = await self._scope(boundary, tenant)
                if scope is None:  # no registered tenant, so no row of its own
                    continue
                for name in self._tables:
                    under = _tenant_of(name, tenant, scope)
                    counts[name] += len(await self._rows(boundary, name, ids, under))
        finally:
            await boundary.close()
        return counts

    async def replay(self, candidate: ModelQuarantineCandidate) -> None:
        tenant, correlation_id = candidate.identity
        boundary = self._boundary()
        try:
            scope = await self._scope(boundary, tenant)
            if scope is not None and await self._held(
                boundary, tenant, correlation_id, scope
            ):
                return
            meta = MessageMeta(
                topic=candidate.topic,
                partition=candidate.partition,
                offset=candidate.offset,
                fallback_id=deterministic_correlation_id(
                    candidate.topic, candidate.partition, candidate.offset
                ),
            )
            await boundary.project(candidate.topic, dict(candidate.data), meta)
            # The writer answers True for a body it dead-lettered, so read back.
            if scope is None or not await self._rows(
                boundary, _EVENTS, [correlation_id], scope
            ):
                raise RuntimeError("the writer wrote no delegation row")
        finally:
            await boundary.close()

    async def _scope(
        self, boundary: DelegationRedriveBoundary, tenant: str
    ) -> str | None:
        """The tenant the record's rows are under; ``None`` when unregistered."""
        runner = await boundary.writer()
        try:
            resolved = await async_resolve_write_tenant_uuid(runner.db, tenant)
        except TenantRegistryResolutionError:
            return None
        return resolve_write_tenant(resolved, table=_EVENTS)

    async def _rows(
        self,
        boundary: DelegationRedriveBoundary,
        name: str,
        correlation_ids: list[str],
        tenant: str,
    ) -> list[dict[str, Any]]:
        runner = await boundary.writer()
        # The applied-events table declares write access only.
        database = runner.db_for(name, operation="write")
        rows: list[dict[str, Any]] = await database.execute(
            f"SELECT * FROM {self._tables[name]} "
            "WHERE correlation_id = ANY($1::text[])",
            correlation_ids,
            tenant=tenant,
        )
        return rows

    async def _held(
        self,
        boundary: DelegationRedriveBoundary,
        tenant: str,
        correlation_id: str,
        scope: str,
    ) -> bool:
        rows = await self._rows(boundary, _EVENTS, [correlation_id], scope)
        # A row the quality gate opened holds no terminal yet.
        if not rows or rows[0].get("terminal_ok") is None:
            return False
        cost = resolve_tier_cost(str(rows[0].get("cost_tier_name") or ""))
        if cost is None or cost.monthly_cap_usd is None:
            return True
        under = _tenant_of(_APPLIED, tenant, scope)
        return bool(await self._rows(boundary, _APPLIED, [correlation_id], under))
