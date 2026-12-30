# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The two ports of the pass: the Concord list and the work ledger over the bus."""

from __future__ import annotations

from datetime import datetime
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
    async def recorded_rows(self, oldest_sent_at: datetime) -> tuple[str, ...]:
        """The rows of earlier passes that can name a message sent at ``oldest_sent_at`` or later.

        All of them, or ``ConcordLedgerUnreadableError``.
        """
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
