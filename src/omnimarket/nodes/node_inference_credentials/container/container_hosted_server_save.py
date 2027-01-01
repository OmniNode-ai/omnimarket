# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which handler answers ``ProtocolHostedServerSave`` in this process."""

from __future__ import annotations

from typing import Final

from omnimarket.nodes.node_inference_credentials.handlers.handler_hosted_server_save import (
    HandlerHostedServerSave,
)
from omnimarket.protocols.protocol_hosted_server_save import (
    ProtocolHostedServerSave,
)

HOSTED_SERVER_SAVE: Final[ProtocolHostedServerSave] = HandlerHostedServerSave()
