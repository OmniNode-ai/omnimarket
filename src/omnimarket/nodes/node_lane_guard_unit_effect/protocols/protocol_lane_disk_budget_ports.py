# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What one size check over the guarded lanes of a host reads and writes (OMN-28680)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Protocol

from omnimarket.models.overlay_documents.model_lane_disk_limits_overlay import (
    ModelLaneDiskLimitsOverlay,
)
from omnimarket.nodes.node_lane_guard_unit_effect.models.model_lane_disk_budget import (
    ModelLaneDiskBudgetDeclaration,
)
from omnimarket.nodes.node_lane_guard_unit_effect.runtime_lane_guard_host import Proc
from omnimarket.nodes.node_reading_writer_effect.protocols import ModelAppendOutcome


class ProtocolLaneDiskBudgetPorts(Protocol):
    """Everything one pass uses, resolved from the container."""

    def declared(self) -> ModelLaneDiskBudgetDeclaration:
        """The contract's ``disk_budget`` block."""
        ...

    def limits(self) -> ModelLaneDiskLimitsOverlay | None:
        """The settings store's limits as this host holds them; None when it holds none, and an unusable copy raises."""
        ...

    def processes(self) -> Sequence[Proc]:
        """The host's process table, with the unit each process carries."""
        ...

    def folder_of(self, pid: int) -> str:
        """The folder a process stands in; empty when it cannot be read."""
        ...

    def append(self, row: str) -> ModelAppendOutcome:
        """Write one row to the work record."""
        ...


#: The key the container holds the ports under.
LANE_DISK_BUDGET_PORTS: type[Any] = ProtocolLaneDiskBudgetPorts

__all__ = ["LANE_DISK_BUDGET_PORTS", "ProtocolLaneDiskBudgetPorts"]
