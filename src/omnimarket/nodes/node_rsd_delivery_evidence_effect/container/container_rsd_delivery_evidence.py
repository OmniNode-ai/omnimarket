# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Everything the port binding composes. Every read uses the requested lane."""

from typing import Final

from omnimarket.handlers.scm.handler_gateway_read_client import (
    HandlerGatewayReadClient,
    read_over_bus,
)
from omnimarket.nodes.node_factory_floor_effect.source_loader import (
    OWN_CONTRACT_PATH,
    load_contract,
)
from omnimarket.nodes.node_pr_state_read_effect.handlers.handler_pr_state_page_source import (
    HandlerPrStatePageSource,
    open_projection_client,
)
from omnimarket.nodes.node_pr_state_read_effect.handlers.handler_pr_state_read import (
    HandlerPrStateRead,
)
from omnimarket.nodes.node_required_contexts_read_compute.handlers.handler_required_contexts_read import (
    HandlerRequiredContextsRead,
)
from omnimarket.nodes.node_rsd_delivery_evidence_effect.handlers.handler_delivery_proof import (
    DeliveryProof,
)
from omnimarket.nodes.node_rsd_delivery_evidence_effect.handlers.handler_rsd_delivery_evidence import (
    ProjectionRead,
)
from omnimarket.nodes.node_ticket_closer_scheduled_effect.handlers.ticket_bus_call import (
    bus_ticket_call,
)

# The factory floor's freshness bars for the same branch audit projection.
FLOOR_BARS: Final = load_contract(OWN_CONTRACT_PATH).runtime.source_max_age_min

__all__ = [
    "FLOOR_BARS",
    "DeliveryProof",
    "HandlerGatewayReadClient",
    "HandlerPrStatePageSource",
    "HandlerPrStateRead",
    "HandlerRequiredContextsRead",
    "ProjectionRead",
    "bus_ticket_call",
    "open_projection_client",
    "read_over_bus",
]
