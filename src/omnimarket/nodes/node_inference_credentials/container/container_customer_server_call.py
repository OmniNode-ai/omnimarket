# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which handler answers ``ProtocolCustomerServerCall`` in this process."""

from __future__ import annotations

from typing import Final

from omnimarket.nodes.node_inference_credentials.handlers.handler_customer_server_call import (
    HandlerCustomerServerCall,
)
from omnimarket.protocols.protocol_customer_server_call import (
    ProtocolCustomerServerCall,
)

CUSTOMER_SERVER_CALL: Final[ProtocolCustomerServerCall] = HandlerCustomerServerCall()
