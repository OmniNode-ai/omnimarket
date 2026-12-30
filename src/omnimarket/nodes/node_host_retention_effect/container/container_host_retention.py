# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The composition root of the node: the services a handler built with no container resolves from.

The node's command line, its host ticks and the runtime's zero-argument construction build the handlers this way. It binds the
one settings reading to its protocol and answers ``get_service`` for nothing else.
"""

from __future__ import annotations

from types import SimpleNamespace

from omnimarket.nodes.node_host_retention_effect.handlers.handler_host_retention_settings import (
    HandlerHostRetentionSettings,
)
from omnimarket.nodes.node_host_retention_effect.protocols.protocol_host_retention_settings import (
    SETTINGS_PROTOCOL,
)

HOST_RETENTION_SERVICES = SimpleNamespace(
    get_service={SETTINGS_PROTOCOL: HandlerHostRetentionSettings()}.__getitem__
)
