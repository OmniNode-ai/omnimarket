# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The limited size walk the retention handler asks its container for."""

from __future__ import annotations

from typing import Any, Protocol

from omnimarket.nodes.node_host_retention_effect.models.model_uv_cache_size_walk import (
    ModelUvCacheSizeWalk,
    ModelUvCacheSizeWalkRequest,
)


class ProtocolUvCacheSizeWalk(Protocol):
    """Size a uv cache on a limited number of CPUs."""

    def handle(self, request: ModelUvCacheSizeWalkRequest) -> ModelUvCacheSizeWalk: ...


# A Protocol is the container's service key; it is never instantiated.
SIZE_WALK_PROTOCOL: type[Any] = ProtocolUvCacheSizeWalk
