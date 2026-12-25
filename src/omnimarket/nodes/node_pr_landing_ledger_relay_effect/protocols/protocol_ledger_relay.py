# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ledger append port of node_pr_landing_ledger_relay_effect (OMN-27687)."""

from __future__ import annotations

from typing import Protocol

from omnimarket.models.work_ledger_append import (
    ModelWorkLedgerAppendReceipt,
    ModelWorkLedgerAppendRequest,
)


class ProtocolLandingLedgerAppender(Protocol):
    """Send one row to the ledger host over the bus and wait for its receipt.

    Returns None when no receipt arrived within ``timeout_s``.
    """

    async def append(
        self, request: ModelWorkLedgerAppendRequest, *, timeout_s: float
    ) -> ModelWorkLedgerAppendReceipt | None: ...


__all__ = ["ProtocolLandingLedgerAppender"]
