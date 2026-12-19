# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The two ports the Mac-step surface acts through (moved from the removed lab-fill effect node, OMN-24579)."""

from __future__ import annotations

from typing import Protocol

from omnimarket.models.work_ledger_append import (
    ModelWorkLedgerAppendReceipt,
    ModelWorkLedgerAppendRequest,
)


class ProtocolLabFillClock(Protocol):
    def now_epoch_s(self) -> float: ...

    def sleep(self, seconds: float) -> None: ...


class ProtocolLabFillStatusAppender(Protocol):
    """Appends exact ledger rows through the ledger host's bus append."""

    async def append(
        self, request: ModelWorkLedgerAppendRequest, *, timeout_s: float
    ) -> ModelWorkLedgerAppendReceipt | None: ...
