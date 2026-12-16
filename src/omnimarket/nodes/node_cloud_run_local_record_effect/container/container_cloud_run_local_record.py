# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The one place that builds the cloud run recorder's container and handler."""

from __future__ import annotations

from omnibase_core.container import ModelONEXContainer
from omnibase_core.utils.util_run_coro_sync import run_coro_sync

from omnimarket.cloud.model_cloud_delegation import ModelCloudDelegationReceipt
from omnimarket.nodes.node_cloud_run_local_record_effect.adapters.adapter_cloud_run_projection import (
    AdapterCloudRunProjection,
)
from omnimarket.nodes.node_cloud_run_local_record_effect.handlers.handler_cloud_run_local_record import (
    PROJECTION_PROTOCOL,
    HandlerCloudRunLocalRecord,
)
from omnimarket.nodes.node_projection_delegation.handlers.handler_projection_delegation import (
    HandlerProjectionDelegation,
)


def build_handler(projection: object | None = None) -> HandlerCloudRunLocalRecord:
    """The handler as the runtime builds it: from a container holding the projection."""
    container = ModelONEXContainer()
    run_coro_sync(
        container.service_registry.register_instance(
            interface=PROJECTION_PROTOCOL,
            instance=projection
            or AdapterCloudRunProjection(HandlerProjectionDelegation),
        )
    )
    return HandlerCloudRunLocalRecord(container)


def record_gateway_run(
    obj: object,
    receipt: ModelCloudDelegationReceipt,
    task_type: str | None,
    endpoint_url: str,
) -> None:
    """Add the run to the local Runs page; a run first seen by ``receipt`` has no task type."""
    build_handler().record_on_local_dashboard(obj, receipt, task_type, endpoint_url)
