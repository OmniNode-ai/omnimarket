# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The one place that binds the workflow gateway's handlers."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from uuid import UUID

from omnimarket.nodes.node_workflow_gateway_effect.handlers.handler_tenant_key_register import (
    HandlerTenantKeyRegister,
)
from omnimarket.nodes.node_workflow_gateway_effect.handlers.handler_workflow_contracts_read import (
    HandlerWorkflowContractsRead,
)
from omnimarket.nodes.node_workflow_gateway_effect.handlers.handler_workflow_receipt_read import (
    HandlerWorkflowReceiptRead,
)
from omnimarket.nodes.node_workflow_gateway_effect.handlers.handler_workflow_status_read import (
    HandlerWorkflowStatusRead,
)
from omnimarket.nodes.node_workflow_gateway_effect.handlers.handler_workflow_submit import (
    HandlerWorkflowSubmit,
)
from omnimarket.nodes.node_workflow_gateway_effect.handlers.workflow_catalog import (
    WorkflowCatalog,
)
from omnimarket.nodes.node_workflow_gateway_effect.models.model_workflow_handler_settings import (
    ModelWorkflowSubmitSettings,
)
from omnimarket.nodes.node_workflow_gateway_effect.protocols.protocol_workflow_publisher import (
    ProtocolWorkflowPublisher,
)
from omnimarket.nodes.node_workflow_gateway_effect.protocols.protocol_workflow_rate_limiter import (
    ProtocolWorkflowRateLimiter,
)
from omnimarket.nodes.node_workflow_gateway_effect.protocols.protocol_workflow_store import (
    ProtocolWorkflowStore,
)


def build_workflow_submit(
    *,
    catalog: WorkflowCatalog,
    store: ProtocolWorkflowStore,
    publisher: ProtocolWorkflowPublisher,
    rate_limiter: ProtocolWorkflowRateLimiter,
    settings: ModelWorkflowSubmitSettings,
    clock: Callable[[], datetime],
    new_uuid: Callable[[], UUID],
) -> HandlerWorkflowSubmit:
    """The submit handler over the given catalog, store, publisher and limiter."""
    return HandlerWorkflowSubmit(
        catalog=catalog,
        store=store,
        publisher=publisher,
        rate_limiter=rate_limiter,
        settings=settings,
        clock=clock,
        new_uuid=new_uuid,
    )


def build_workflow_status_read(
    *,
    store: ProtocolWorkflowStore,
) -> HandlerWorkflowStatusRead:
    """The status read handler over the given store."""
    return HandlerWorkflowStatusRead(store=store)


def build_workflow_receipt_read(
    *,
    store: ProtocolWorkflowStore,
) -> HandlerWorkflowReceiptRead:
    """The receipt read handler over the given store."""
    return HandlerWorkflowReceiptRead(store=store)


def build_workflow_contracts_read(
    *,
    catalog: WorkflowCatalog,
) -> HandlerWorkflowContractsRead:
    """The contracts read handler over the given catalog."""
    return HandlerWorkflowContractsRead(catalog=catalog)


def build_tenant_key_register() -> HandlerTenantKeyRegister:
    """The tenant key registration handler, with its own store and bus."""
    return HandlerTenantKeyRegister()
