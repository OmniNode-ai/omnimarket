# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The composition root of the node: the services a handler built with no container resolves from.

The node's command line, its host ticks and the runtime's zero-argument construction build the handlers this way. It binds the
settings reading and the limited uv size walk to their protocols and answers ``get_service`` for nothing else.
"""

from __future__ import annotations

from types import SimpleNamespace

from omnimarket.nodes.node_host_retention_effect.handlers.handler_host_retention_settings import (
    HandlerHostRetentionSettings,
)
from omnimarket.nodes.node_host_retention_effect.handlers.handler_uv_cache_size_walk import (
    HandlerUvCacheSizeWalk,
)
from omnimarket.nodes.node_host_retention_effect.protocols.protocol_host_retention_settings import (
    SETTINGS_PROTOCOL,
)
from omnimarket.nodes.node_host_retention_effect.protocols.protocol_uv_cache_size_walk import (
    SIZE_WALK_PROTOCOL,
)

HOST_RETENTION_SERVICES = SimpleNamespace(
    get_service={
        SETTINGS_PROTOCOL: HandlerHostRetentionSettings(),
        SIZE_WALK_PROTOCOL: HandlerUvCacheSizeWalk(),
    }.__getitem__
)
