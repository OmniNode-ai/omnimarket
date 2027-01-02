# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A read of one day and topic of the ledger."""

from __future__ import annotations

from typing import Protocol

from omnimarket.models.ledger_day_archive import (
    ModelLedgerDayRead,
    ModelLedgerDayRows,
)


class ProtocolLedgerDayRows(Protocol):
    def handle(self, request: ModelLedgerDayRead) -> ModelLedgerDayRows: ...
