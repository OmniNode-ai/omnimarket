# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which handler answers ``ProtocolProviderRequestFields`` in this process."""

from __future__ import annotations

from typing import Final

from omnimarket.handlers.handler_provider_request_fields import (
    HandlerProviderRequestFields,
)
from omnimarket.nodes.node_provider_request_fields_compute.protocols.protocol_provider_request_fields import (
    ProtocolProviderRequestFields,
)

PROVIDER_REQUEST_FIELDS: Final[ProtocolProviderRequestFields] = (
    HandlerProviderRequestFields()
)
