# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which handler answers ``ProtocolCustomerModelList`` in this process."""

from __future__ import annotations

from typing import Final

from omnimarket.nodes.node_delegation_orchestrator.handlers.handler_customer_model_list import (
    HandlerCustomerModelList,
)
from omnimarket.nodes.node_delegation_orchestrator.protocols.protocol_customer_model_list import (
    ProtocolCustomerModelList,
)

CUSTOMER_MODEL_LIST: Final[ProtocolCustomerModelList] = HandlerCustomerModelList()
