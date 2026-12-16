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

from collections.abc import Callable

from omnimarket.cloud.model_cloud_delegation import ModelCloudDelegationReceipt
from omnimarket.events.topics import DELEGATION_COMPLETED_TOPIC_V1
from omnimarket.local_deployment.tenant_identity import (
    ensure_install_identity_mirrored,
    resolve_local_deployment_tenant_id,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_delegation_result import (
    ModelDelegationResult,
)
from omnimarket.nodes.node_delegation_routing_reducer.handlers.handler_delegation_routing import (
    TENANT_OVERLAY_TIER_NAME,
)
from omnimarket.nodes.node_projection_delegation.handlers.handler_projection_delegation import (
    HandlerProjectionDelegation,
)
from omnimarket.projection.sqlite_database import SqliteDatabaseAdapter

_RUNS_TABLE = "delegation_events"
_COMPLETED = "completed"
#: The receipt names no task type; a run first seen through ``onex cloud receipt``
#: is listed under this until a later ``delegate`` of the same run says otherwise.
UNKNOWN_TASK_TYPE = "unknown"


class CloudRunNotRecordableError(Exception):
    """The receipt cannot be written as a faithful row; the message names why."""


def record_cloud_run_locally(
    receipt: ModelCloudDelegationReceipt,
    *,
    task_type: str,
    endpoint_url: str,
    db: SqliteDatabaseAdapter,
    projection_factory: Callable[[], HandlerProjectionDelegation],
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
    # Built only now: the handler loads its projection contract when it is created,
    # and a run already stored (or one refused above) needs no handler at all.
    projection_factory().handle(
        {
            **result.model_dump(mode="json"),
            "_db": db,
            "_event_type": DELEGATION_COMPLETED_TOPIC_V1,
        }
    )
    return True
