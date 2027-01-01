# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which handler answers ``ProtocolCloudRunEnd`` in this process."""

from __future__ import annotations

from typing import Final

from omnimarket.nodes.node_hook_delegate_effect.handlers.handler_cloud_run_end import (
    HandlerCloudRunEnd,
)
from omnimarket.nodes.node_hook_delegate_effect.protocols.protocol_cloud_run_end import (
    ProtocolCloudRunEnd,
)

CLOUD_RUN_END: Final[ProtocolCloudRunEnd] = HandlerCloudRunEnd()
