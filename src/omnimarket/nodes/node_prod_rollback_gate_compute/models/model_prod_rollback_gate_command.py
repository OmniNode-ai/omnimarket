# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Command model for the prod rollback gate compute node.

Canonical owner is ``omnimarket.events.runtime_rollback`` -- an orchestrator
builds this command and this COMPUTE node consumes it, so it is a shared
cross-node type. This module re-exports it from the owner so the node has a
single source of truth without a duplicate definition or a cross-node reach-in.
"""

from __future__ import annotations

from omnimarket.events.runtime_rollback import ModelProdRollbackGateCommand

__all__: list[str] = ["ModelProdRollbackGateCommand"]
