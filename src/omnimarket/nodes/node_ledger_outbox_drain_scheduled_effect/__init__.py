# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_ledger_outbox_drain_scheduled_effect: the ledger outbox drain on the runtime tick."""

from omnimarket.nodes.node_ledger_outbox_drain_scheduled_effect.handlers.handler_ledger_outbox_drain_scheduled import (
    HandlerLedgerOutboxDrainScheduled,
)

__all__ = [
    "HandlerLedgerOutboxDrainScheduled",
    "NodeLedgerOutboxDrainScheduledEffect",
]


class NodeLedgerOutboxDrainScheduledEffect(HandlerLedgerOutboxDrainScheduled):
    """ONEX entry-point wrapper for HandlerLedgerOutboxDrainScheduled."""
