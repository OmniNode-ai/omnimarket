# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The in-memory source of delegation pick-up runs (OMN-19132 AC8); the HTTP source is in the node's handler."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_delegation_queue_wait import (
    ModelDelegationPickupPage,
    ModelDelegationPickupRun,
)
from omnimarket.nodes.node_lab_alarm.protocols import (
    DelegationPickupUnreadableError,
)


class InMemoryDelegationPickupSource:
    """Serves the runs it holds, or refuses with ``unreadable``."""

    def __init__(
        self,
        runs: Sequence[ModelDelegationPickupRun] = (),
        unreadable: str | None = None,
    ) -> None:
        self.runs = tuple(runs)
        self.unreadable = unreadable

    def read(self, since: datetime) -> ModelDelegationPickupPage:
        if self.unreadable is not None:
            raise DelegationPickupUnreadableError(self.unreadable)
        return ModelDelegationPickupPage(runs=self.runs)


__all__ = ["InMemoryDelegationPickupSource"]
