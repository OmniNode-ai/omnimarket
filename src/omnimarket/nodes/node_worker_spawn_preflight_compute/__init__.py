# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_worker_spawn_preflight_compute: refuse a worker spawn whose hook environment lacks its ledger and bus settings (OMN-26027)."""

from omnimarket.nodes.node_worker_spawn_preflight_compute.handlers.handler_worker_spawn_preflight import (
    HandlerWorkerSpawnPreflight,
)


class NodeWorkerSpawnPreflightCompute(HandlerWorkerSpawnPreflight):
    """ONEX entrypoint for the worker spawn preflight."""


__all__ = ["HandlerWorkerSpawnPreflight", "NodeWorkerSpawnPreflightCompute"]
