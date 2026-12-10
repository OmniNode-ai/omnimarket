# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Projection writer for the required-contexts read model (OMN-26316).

Shape followed from ``HostDiskProjectionWriter`` (node_projection_host_disk): in-process dispatch, one adapter and one
loop per message. The audit time is the order, and the conflict arm's WHERE refuses a write that is not newer than the
stored row (an older audit and an exact redelivery alike).
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml

from omnimarket.models.model_projection_request import ModelProjectionRequest
from omnimarket.nodes.node_projection_required_contexts.models import (
    ModelRequiredContextsAuditEvent,
    ModelRequiredContextsProjectionApplied,
    ModelRequiredContextsProjectionResult,
    ModelRequiredContextsRow,
)
from omnimarket.projection.runner import BaseProjectionRunner, MessageMeta

if TYPE_CHECKING:
    from omnimarket.adapters.asyncpg_adapter import AsyncpgAdapter

TABLE_REQUIRED_CONTEXTS = "omninode_internal.required_contexts"
ROWS_UPSERTED_KEY = "rows_upserted"
ROWS_REFUSED_KEY = "rows_refused_by_ordering_guard"

_UPSERT = f"""
    INSERT INTO {TABLE_REQUIRED_CONTEXTS} (
        repo, branch, contexts, audited_at, audit_count, first_seen_at, updated_at
    )
    VALUES ($1, $2, $3::jsonb, $4, 1, NOW(), NOW())
    ON CONFLICT (repo, branch) DO UPDATE SET
        contexts = EXCLUDED.contexts,
        audited_at = EXCLUDED.audited_at,
        audit_count = {TABLE_REQUIRED_CONTEXTS}.audit_count + 1,
        updated_at = NOW()
    WHERE {TABLE_REQUIRED_CONTEXTS}.audited_at < EXCLUDED.audited_at
    RETURNING repo, branch, audited_at, audit_count, projection_cursor
"""


class HandlerProjectionRequiredContexts:
    """Folds one audit event into one row per repository and branch it read."""

    def handle(
        self, request: ModelRequiredContextsAuditEvent
    ) -> ModelRequiredContextsProjectionResult:
        return ModelRequiredContextsProjectionResult(
            audited_at=request.audited_at,
            rows=tuple(
                ModelRequiredContextsRow(
                    repo=entry.repo,
                    branch=entry.branch,
                    contexts=entry.contexts,
                    audited_at=request.audited_at,
                )
                for entry in request.required_contexts
            ),
        )


def _params(row: ModelRequiredContextsRow) -> tuple[Any, ...]:
    return (row.repo, row.branch, row.contexts_json(), row.audited_at)


class RequiredContextsProjectionWriter(BaseProjectionRunner):
    """Projects the audit event into the required-contexts read model."""

    onex_runtime_inprocess_dispatch = True

    def __init__(self, contract_path: Path | None = None) -> None:
        super().__init__()
        _path = contract_path or Path(__file__).parent.parent / "contract.yaml"
        with open(_path) as handle:
            self._contract: dict[str, Any] = yaml.safe_load(handle)
        self._derive = HandlerProjectionRequiredContexts()

    @property
    def subscribe_topics(self) -> list[str]:
        return list(self._contract.get("event_bus", {}).get("subscribe_topics", []))

    @property
    def topics(self) -> list[str]:
        return self.subscribe_topics

    def project_request(self, request: ModelProjectionRequest) -> dict[str, Any]:
        data = dict(request.payload)
        topic = request.topic_or("")
        meta = request.message_meta(topic)
        return asyncio.run(self._project_one_message(topic, data, meta))

    def _adapter_for_one_message(self) -> AsyncpgAdapter:
        from omnimarket.adapters.asyncpg_adapter import AsyncpgAdapter

        return AsyncpgAdapter(dsn=self.db.dsn, min_size=1, max_size=2)

    async def _project_one_message(
        self, topic: str, data: dict[str, Any], meta: MessageMeta
    ) -> dict[str, Any]:
        db = self._adapter_for_one_message()
        await db.connect()
        try:
            return await self._project_event(topic, data, db)
        finally:
            await db.close()

    async def project_event(
        self, topic: str, data: dict[str, Any], meta: MessageMeta
    ) -> bool:
        await self._project_event(topic, data, self.db)
        return True

    def build_request(
        self, topic: str, data: Mapping[str, Any]
    ) -> ModelRequiredContextsAuditEvent:
        if topic not in self.subscribe_topics:
            msg = f"node_projection_required_contexts does not consume topic {topic!r}"
            raise ValueError(msg)
        payload = {key: value for key, value in data.items() if not key.startswith("_")}
        return ModelRequiredContextsAuditEvent.model_validate(payload)

    @staticmethod
    def applied(outcome: Mapping[str, Any]) -> ModelRequiredContextsProjectionApplied:
        return ModelRequiredContextsProjectionApplied(
            audited_at=outcome["audited_at"],
            rows_upserted=outcome[ROWS_UPSERTED_KEY],
            rows_refused=outcome[ROWS_REFUSED_KEY],
        )

    async def _project_event(
        self, topic: str, data: dict[str, Any], db: AsyncpgAdapter
    ) -> dict[str, Any]:
        result = self._derive.handle(self.build_request(topic, data))
        written: list[dict[str, Any]] = []
        for row in result.rows:
            written.extend(dict(w) for w in await db.execute(_UPSERT, *_params(row)))
        return {
            "audited_at": result.audited_at,
            ROWS_UPSERTED_KEY: len(written),
            ROWS_REFUSED_KEY: len(result.rows) - len(written),
            "rows": written,
        }


__all__ = [
    "ROWS_REFUSED_KEY",
    "ROWS_UPSERTED_KEY",
    "TABLE_REQUIRED_CONTEXTS",
    "RequiredContextsProjectionWriter",
]
