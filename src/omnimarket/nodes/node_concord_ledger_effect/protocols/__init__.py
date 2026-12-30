# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The two ports of the pass: the Concord list and the work ledger over the bus."""

from __future__ import annotations

from typing import Protocol

from omnimarket.models.work_ledger_append import (
    ModelWorkLedgerAppendReceipt,
    ModelWorkLedgerAppendRequest,
)
from omnimarket.nodes.node_concord_ledger_effect.models.model_concord_ledger import (
    ModelConcordMessageRecorded,
)


class ConcordLedgerUnreadableError(Exception):
    """The ledger's recorded rows could not be read whole."""


class ConcordLedgerBusError(Exception):
    """The bus did not take or did not answer a write; the pass stops and a later one goes on."""


class ProtocolConcordList(Protocol):
    def message_list(self, limit: int) -> tuple[dict[str, object], ...]:
        """The newest ``limit`` messages of every agent; raises when Concord does not answer."""
        ...


class ProtocolConcordLedger(Protocol):
    async def recorded_rows(self) -> tuple[str, ...]:
        """The ledger rows of earlier passes, whole, or ``ConcordLedgerUnreadableError``."""
        ...

    async def publish(self, event: ModelConcordMessageRecorded) -> None:
        """Publish one message event."""
        ...

    async def append(
        self, request: ModelWorkLedgerAppendRequest
    ) -> ModelWorkLedgerAppendReceipt: ...


__all__ = [
    "ConcordLedgerBusError",
    "ConcordLedgerUnreadableError",
    "ProtocolConcordLedger",
    "ProtocolConcordList",
]
