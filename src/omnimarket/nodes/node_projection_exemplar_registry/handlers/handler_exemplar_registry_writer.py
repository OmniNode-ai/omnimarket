# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Rule-7a effect writer of the exemplar registry (OMN-21128).

A decided admission event is reconciled against the current rows of its
repository by the shared pure exemplar registry rule, called in process, and each
planned row is upserted into ``omninode_internal.exemplar_registry``. Every row
names the admission event that wrote it. A redelivered event carries the same
``observed_at`` and writes no row; an event older than any row of its repository
writes nothing. Both count the planned rows as refused by the ordering guard, so
they are still reported as handled. An event that plans no row says so in
``events_not_applicable``.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

from omnimarket.handlers.exemplar_registry.reconcile_rule import (
    reconcile_exemplar_registry,
)
from omnimarket.models.exemplar_admission import (
    ModelAdmissionDecision,
    ModelAdmissionViolation,
    ModelExemplarAdmissionDecided,
    ModelExemplarAdmissionResult,
    ModelExemplarDecidedEntry,
)
from omnimarket.models.exemplar_registry import (
    ModelExemplarRegistryOperation,
    ModelExemplarRegistryReconcileRequest,
    ModelExemplarRegistryRow,
)
from omnimarket.models.model_projection_request import ModelProjectionRequest
from omnimarket.projection.runner import (
    BaseProjectionRunner,
    MessageMeta,
)

_SELECT_ROWS = """
    SELECT node_id, commit_sha, node_archetype, contract_path, handler_module,
           content_sha256, version_digest, state, observed_at
    FROM omninode_internal.exemplar_registry
    WHERE repository = $1
"""

_UPSERT_ROW = """
    INSERT INTO omninode_internal.exemplar_registry (
        repository, node_id, commit_sha, node_archetype, contract_path,
        handler_module, content_sha256, version_digest, state, reason_codes,
        receipt, admission_event_id, observed_at
    )
    VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10::jsonb, $11::jsonb, $12, $13)
    ON CONFLICT (repository, node_id)
    DO UPDATE SET
        commit_sha = EXCLUDED.commit_sha,
        node_archetype = EXCLUDED.node_archetype,
        contract_path = EXCLUDED.contract_path,
        handler_module = EXCLUDED.handler_module,
        content_sha256 = EXCLUDED.content_sha256,
        version_digest = EXCLUDED.version_digest,
        state = EXCLUDED.state,
        reason_codes = EXCLUDED.reason_codes,
        receipt = EXCLUDED.receipt,
        admission_event_id = EXCLUDED.admission_event_id,
        observed_at = EXCLUDED.observed_at
    WHERE omninode_internal.exemplar_registry.observed_at < EXCLUDED.observed_at
    RETURNING node_id
"""


def _admission(event: ModelExemplarAdmissionDecided) -> ModelExemplarAdmissionResult:
    """The reconcile rule's input, rebuilt from the decided event.

    The event carries no coverage, size or rank, and the rule reads none of
    them; they are filled as unknown.
    """
    decisions = [
        ModelAdmissionDecision(
            node_id=entry.node_id,
            node_archetype=entry.node_archetype,
            contract_path=entry.contract_path,
            handler_module=entry.handler_module,
            content_sha256=entry.content_sha256,
            admitted=entry.admitted,
            violations=[
                ModelAdmissionViolation(code=code) for code in entry.reason_codes
            ],
            coverage_state="unknown",
            coverage_percent=None,
            handler_lines=0,
            rank=None,
            receipt=entry.receipt,
        )
        for entry in event.decisions
    ]
    admitted = sum(entry.admitted for entry in event.decisions)
    return ModelExemplarAdmissionResult(
        repository=event.repository,
        commit=event.commit,
        observed_at=event.observed_at,
        gate=event.gate,
        gate_version=event.gate_version,
        rules_version=event.rules_version,
        pure_import_list_version=event.pure_import_list_version,
        decisions=decisions,
        admitted_by_archetype={},
        admitted_count=admitted,
        refused_count=len(decisions) - admitted,
    )


def _row_values(
    event: ModelExemplarAdmissionDecided,
    operation: ModelExemplarRegistryOperation,
    entry: ModelExemplarDecidedEntry | None,
    current: dict[str, Any] | None,
) -> tuple[Any, ...]:
    """The upsert's parameters.

    A row that stays or becomes active describes the version admitted now. A row
    that is deprecated or revoked keeps describing the version it admitted
    before, its commit included, and carries no receipt.
    """
    source = (
        {**entry.model_dump(), "commit_sha": event.commit}
        if entry is not None and operation.lifecycle_after == "active"
        else current
    )
    assert source is not None  # a non-active operation exists only for a row
    return (
        event.repository,
        operation.node_id,
        source["commit_sha"],
        source["node_archetype"],
        source["contract_path"],
        source["handler_module"],
        source["content_sha256"],
        operation.version_digest,
        operation.lifecycle_after,
        json.dumps(operation.reason_codes),
        None if operation.receipt is None else operation.receipt.model_dump_json(),
        event.admission_event_id,
        event.observed_at,
    )


class HandlerExemplarRegistryWriter(BaseProjectionRunner):
    """One loop and pool per dispatch; a declined row counts as handled.

    In-process dispatch only: the runtime subscribes from the contract and names
    the topic of each delivery, so the writer holds no contract and no consume
    loop of its own.
    """

    onex_runtime_inprocess_dispatch = True

    @property
    def topics(self) -> list[str]:
        """No topics of its own: the contract, not the writer, subscribes."""
        return []

    def project_request(self, request: ModelProjectionRequest) -> dict[str, Any]:
        # The kernel seam's keys (``_db`` and friends) are not event fields.
        data = {k: v for k, v in request.payload.items() if not k.startswith("_")}
        meta = request.message_meta(request.topic_or(""))
        return asyncio.run(self._project_one_message(data, meta))

    async def _project_one_message(
        self, data: dict[str, Any], meta: MessageMeta
    ) -> dict[str, Any]:
        await self.db.connect()
        try:
            return await self._project_event(data, meta)
        finally:
            await self.db.close()

    async def project_event(
        self, topic: str, data: dict[str, Any], meta: MessageMeta
    ) -> bool:
        await self._project_event(data, meta)
        return True

    async def _project_event(
        self, data: dict[str, Any], meta: MessageMeta
    ) -> dict[str, Any]:
        del meta
        event = ModelExemplarAdmissionDecided.model_validate(data)
        rows = {
            str(row["node_id"]): row
            for row in await self.db.execute(_SELECT_ROWS, event.repository)
        }
        entries = {entry.node_id: entry for entry in event.decisions}
        plan = reconcile_exemplar_registry(
            ModelExemplarRegistryReconcileRequest(
                repository=event.repository,
                admission=_admission(event),
                content_sha256={
                    node_id: entry.content_sha256 for node_id, entry in entries.items()
                },
                current_rows=[
                    ModelExemplarRegistryRow(
                        logical_source_id=f"{event.repository}/{node_id}",
                        node_id=node_id,
                        version_digest=row["version_digest"],
                        lifecycle=row["state"],
                        commit=row["commit_sha"],
                    )
                    for node_id, row in rows.items()
                ],
            )
        )
        # The per-row guard cannot stop an older event from creating a row, so
        # the whole event is refused when the repository holds a newer one.
        stale = any(row["observed_at"] > event.observed_at for row in rows.values())
        upserted = refused = 0
        for operation in plan.operations:
            returned = (
                []
                if stale
                else await self.db.execute(
                    _UPSERT_ROW,
                    *_row_values(
                        event,
                        operation,
                        entries.get(operation.node_id),
                        rows.get(operation.node_id),
                    ),
                )
            )
            upserted += int(bool(returned))
            refused += int(not returned)
        return {
            "rows_handled": upserted + refused,
            "rows_upserted": upserted,
            "rows_refused_by_ordering_guard": refused,
            "admission_event_id": event.admission_event_id,
            "operations": plan.counts,
            # Nothing admitted and no row to change: the runtime must not read
            # the zero as a lost write.
            "events_not_applicable": int(not plan.operations),
        }
