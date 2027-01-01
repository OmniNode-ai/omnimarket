# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The quarantine replay's projection boundary, resolved from node contracts.

A projection node's own contract names its pure fold, the fold's input model,
its writer and its tables. A record goes through the writer's runtime entry
(``project_request``), so a replay writes what the first projection would have
written, and the writer skips a record it already holds. The counts are read
back under the records' own keys.
"""

from __future__ import annotations

import asyncio
import importlib
import json
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml
from omnibase_infra.runtime.boundary_failure_terminal import (
    ModelBoundaryFailureTerminal,
)
from pydantic import ValidationError

from omnimarket.models.model_projection_request import ModelProjectionRequest
from omnimarket.nodes.node_projection_dlq_redrive_effect.models import (
    ModelQuarantineCandidate,
)
from omnimarket.projection.runner import deterministic_correlation_id
from omnimarket.projection.tenant_isolation import TENANT_GUC

_NODES = Path(__file__).resolve().parents[2]


def _symbol(module: str, name: str) -> Any:
    return getattr(importlib.import_module(module), name)


def load_projection(spec: Mapping[str, Any]) -> Any:
    """The boundary ``spec`` names, or else the contract-driven one."""
    named = spec.get("boundary")
    if named:
        return _symbol(*str(named).rsplit(".", 1))(spec)
    return ContractProjection(spec)


class ContractProjection:
    """One projection writer, described by ``spec`` and its node's contract."""

    def __init__(self, spec: Mapping[str, Any], *, writer: Any = None) -> None:
        contract = yaml.safe_load(
            (_NODES / spec["node"] / "contract.yaml").read_text(encoding="utf-8")
        )
        fold = contract["handler"]
        route = contract["handler_routing"]["handlers"][0]["handler"]
        self._fold = _symbol(fold["module"], fold["class"])()
        self._input = _symbol(*contract["input_model"].rsplit(".", 1))
        self._writer = writer or _symbol(route["module"], route["name"])()
        self._key: dict[str, str] = dict(spec["key"])
        self._request_field: str | None = spec.get("request_field")
        self._row_field: str | None = spec.get("row_field")
        self._tenant_field: str | None = spec.get("tenant_field")
        schemas = {t["name"]: t["schema"] for t in contract["db_io"]["db_tables"]}
        self._tables = {
            name: f"{schemas[name]}.{name}" for name in spec["count_tables"]
        }

    def candidate(
        self, topic: str, data: dict[str, Any]
    ) -> ModelQuarantineCandidate | None:
        try:
            ModelBoundaryFailureTerminal.model_validate(data)
        except ValidationError:
            pass
        else:  # the runtime's own failure notice, which a writer declines
            return None
        body = {self._request_field: data} if self._request_field else data
        row = self._fold.handle(self._input.model_validate(body))
        if self._row_field:
            row = getattr(row, self._row_field)
        if row is None:  # a rehearsal is not projected
            return None
        values = [getattr(row, column) for column in self._key]
        tenant = getattr(row, self._tenant_field) if self._tenant_field else ""
        return ModelQuarantineCandidate(
            identity=(
                str(tenant),
                *(v.isoformat() if isinstance(v, datetime) else str(v) for v in values),
            ),
            topic=topic,
            data=data,
        )

    async def count_present(
        self, candidates: list[ModelQuarantineCandidate]
    ) -> dict[str, int]:
        by_tenant: dict[str, list[dict[str, str]]] = {}
        for c in candidates:
            by_tenant.setdefault(c.identity[0], []).append(
                dict(zip(self._key, c.identity[1:], strict=True))
            )
        columns = ", ".join(f"{name} {kind}" for name, kind in self._key.items())
        join = ", ".join(self._key)
        counts = dict.fromkeys(self._tables, 0)
        db = self._writer.db
        await db.connect()
        try:
            # A tenant table is under row-level security: a read sees one tenant.
            for tenant, keys in by_tenant.items():
                async with db.pool.acquire() as conn, conn.transaction():
                    if tenant:
                        await conn.execute(
                            "SELECT set_config($1, $2, true)", TENANT_GUC, tenant
                        )
                    for name, table in self._tables.items():
                        counts[name] += await conn.fetchval(
                            f"SELECT count(*) FROM {table} AS t "
                            f"JOIN jsonb_to_recordset($1::jsonb) AS r({columns}) "
                            f"USING ({join})",
                            json.dumps(keys),
                        )
        finally:
            await db.close()
        return counts

    async def replay(self, candidate: ModelQuarantineCandidate) -> None:
        request = ModelProjectionRequest(
            topic=candidate.topic,
            partition=candidate.partition,
            offset=candidate.offset,
            has_coordinates=True,
            fallback_id=deterministic_correlation_id(
                candidate.topic, candidate.partition, candidate.offset
            ),
            payload=dict(candidate.data),
        )
        # The runtime's entry opens its own loop and pool for one message.
        await asyncio.to_thread(self._writer.project_request, request)
