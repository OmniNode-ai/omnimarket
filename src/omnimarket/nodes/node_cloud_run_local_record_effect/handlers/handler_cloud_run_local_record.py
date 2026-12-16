# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Write a gateway run into the local dashboard's store (OMN-26622 AC2).

``onex cloud delegate`` and ``onex cloud receipt`` end with a receipt the gateway has
verified against its submission. The local ``onex dashboard`` reads only the local
store, which until now only in-process ``onex delegate`` runs filled. This writes the
cloud run there through the same projection writer, so the Runs page lists it.

Decisions (the ticket owner, 2026-12-14):

* The row carries this install's own tenant. The local dashboard serves only that
  tenant, so another tenant's run still never shows (AC3); the receipt's run id
  (``correlation_id``) is kept, so the page and the receipt name the same run.
* The receipt carries the prompt/completion split and the billed cost since OMN-27553;
  they are written as they are. A receipt with no split (an older gateway) is not
  written at all, and the cause is named, because a total booked as tokens in with
  none out would be a figure nobody measured. A cost the gateway did not measure
  is left unknown, never $0.
* Both commands write; a run already in the store is left as it is, so fetching a
  receipt again never adds a second row or overwrites the task type ``delegate`` gave it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import click

from omnimarket.cloud.model_cloud_delegation import ModelCloudDelegationReceipt
from omnimarket.events.topics import DELEGATION_COMPLETED_TOPIC_V1
from omnimarket.local_deployment.tenant_identity import (
    ensure_install_identity_mirrored,
    resolve_local_deployment_tenant_id,
)
from omnimarket.models.model_tenant_routing_overlay_backend import (
    TENANT_OVERLAY_TIER_NAME,
)
from omnimarket.nodes.node_cloud_run_local_record_effect.models.model_cloud_run_record import (
    ModelCloudRunRecordRequest,
    ModelCloudRunRecordResult,
)
from omnimarket.nodes.node_cloud_run_local_record_effect.protocols.protocol_cloud_run_projection import (
    ProtocolCloudRunProjection,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports.evidence_db_resolution import (
    resolve_local_delegation_evidence_db,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_delegation_result import (
    ModelDelegationResult,
)
from omnimarket.projection.sqlite_database import SqliteDatabaseAdapter

if TYPE_CHECKING:
    from omnibase_core.container import ModelONEXContainer

PROJECTION_PROTOCOL: type[Any] = ProtocolCloudRunProjection

_RUNS_TABLE = "delegation_events"
_COMPLETED = "completed"
#: The receipt names no task type; a run first seen through ``onex cloud receipt``
#: is listed under this until a later ``delegate`` of the same run says otherwise.
UNKNOWN_TASK_TYPE = "unknown"


class CloudRunNotRecordableError(Exception):
    """The receipt cannot be written as a faithful row; the message names why."""


class HandlerCloudRunLocalRecord:
    """Writes a verified gateway receipt into the local store through its container's projection."""

    def __init__(self, container: ModelONEXContainer) -> None:
        self._container = container

    def handle(self, request: ModelCloudRunRecordRequest) -> ModelCloudRunRecordResult:
        """The runtime's entry: record the receipt in this install's own local store."""
        return ModelCloudRunRecordResult(
            recorded=self.record_on_local_dashboard(
                None, request.receipt, request.task_type, request.endpoint_url
            )
        )

    def record(
        self,
        receipt: ModelCloudDelegationReceipt,
        *,
        task_type: str,
        endpoint_url: str,
        db: SqliteDatabaseAdapter,
    ) -> bool:
        """Write ``receipt``'s run into ``db``; return False when it was already there."""
        if receipt.prompt_tokens is None or receipt.completion_tokens is None:
            raise CloudRunNotRecordableError(
                "the gateway receipt carries no prompt/completion token split"
            )
        if (
            receipt.prompt_tokens + receipt.completion_tokens
            != receipt.terminal_total_tokens
        ):
            raise CloudRunNotRecordableError(
                "the gateway receipt's token split does not add up to its total"
            )
        run_id = str(receipt.correlation_id)
        if db.query(_RUNS_TABLE, {"correlation_id": run_id}):
            return False
        tenant = resolve_local_deployment_tenant_id(None)
        ensure_install_identity_mirrored(db)
        # The writer stores a zero cost on an unpriced tier as NULL (Not measured). A
        # receipt cost of None must stay that way, but a cost the gateway measured as
        # exactly 0.0 is a measurement: with no serving tier named the writer keeps the
        # terminal's own cost verbatim, so it stays 0. A positive cost is trusted on the
        # tenant overlay tier.
        cost = receipt.cost_usd if receipt.cost_usd is not None else 0.0
        tier = "" if receipt.cost_usd == 0.0 else TENANT_OVERLAY_TIER_NAME
        result = ModelDelegationResult(
            correlation_id=receipt.correlation_id,
            task_type=task_type,
            model_used=receipt.terminal_model_used,
            endpoint_url=endpoint_url,
            route=receipt.route,
            provider=receipt.provider,
            content=receipt.result_content or "",
            quality_passed=(
                receipt.status == _COMPLETED and receipt.terminal_failure_class is None
            ),
            latency_ms=receipt.terminal_latency_ms,
            prompt_tokens=receipt.prompt_tokens,
            completion_tokens=receipt.completion_tokens,
            total_tokens=receipt.prompt_tokens + receipt.completion_tokens,
            cost_tier_name=tier,
            cumulative_attempt_cost=cost,
            final_attempt_cost=cost,
            fallback_to_claude=False,
            tenant_id=str(tenant),
        )
        # Fetched only now: a run already stored, or a receipt refused above, needs no projection.
        projection: ProtocolCloudRunProjection = self._container.get_service(
            PROJECTION_PROTOCOL
        )
        projection.handle(
            {
                **result.model_dump(mode="json"),
                "_db": db,
                "_event_type": DELEGATION_COMPLETED_TOPIC_V1,
            }
        )
        return True

    def record_on_local_dashboard(
        self,
        obj: object,
        receipt: ModelCloudDelegationReceipt,
        task_type: str | None,
        endpoint_url: str,
    ) -> bool:
        """Add the run to the local ``onex dashboard`` Runs page (OMN-26622 AC2).

        The run has already succeeded and its files are saved, so a local store that
        cannot be written is said in one line and never fails the command. Only a local
        SQLite store is written; a projection binding that names a deployed database is
        not this client's to write into. ``obj`` is the click context's object; a
        ``local_evidence_db`` entry in it names the store (tests), otherwise the
        install's own store is used. ``task_type`` None is a run first seen through
        ``onex cloud receipt``.
        """
        try:
            if isinstance(obj, dict) and "local_evidence_db" in obj:
                db = obj["local_evidence_db"]
            else:
                db = resolve_local_delegation_evidence_db()
            if not isinstance(db, SqliteDatabaseAdapter):
                return False
            return self.record(
                receipt,
                task_type=task_type or UNKNOWN_TASK_TYPE,
                endpoint_url=endpoint_url,
                db=db,
            )
        except CloudRunNotRecordableError as exc:
            click.echo(f"    note: not added to the local dashboard: {exc}", err=True)
            return False
        except Exception as exc:  # the run itself succeeded; say so and go on
            click.echo(
                f"    note: not added to the local dashboard ({type(exc).__name__}); "
                f"onex cloud receipt {receipt.workflow_id} adds it later",
                err=True,
            )
        return False
