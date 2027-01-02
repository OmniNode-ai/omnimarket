# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which handler answers ``ProtocolCloudFailureCause`` in this process."""

from __future__ import annotations

from typing import Final

from omnimarket.nodes.node_onex_setup_effect.handlers.handler_cloud_failure_cause import (
    HandlerCloudFailureCause,
)
from omnimarket.nodes.node_onex_setup_effect.protocols.protocol_cloud_failure_cause import (
    ProtocolCloudFailureCause,
)

CLOUD_FAILURE_CAUSE: Final[ProtocolCloudFailureCause] = HandlerCloudFailureCause()
