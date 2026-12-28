# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Construct the handler bound to node_canonical_architecture_check_compute; it takes no dependency."""

from __future__ import annotations

from omnimarket.nodes.node_canonical_architecture_check_compute.handlers.handler_canonical_architecture_check_compute import (
    HandlerCanonicalArchitectureCheckCompute,
)

create_handler_canonical_architecture_check = HandlerCanonicalArchitectureCheckCompute

__all__ = ["create_handler_canonical_architecture_check"]
