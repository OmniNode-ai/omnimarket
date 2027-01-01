# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The Parquet form of a ledger day and the hash of its rows."""

from __future__ import annotations

from typing import Protocol

from omnimarket.models.ledger_day_archive import (
    ModelLedgerArchiveRow,
    ModelLedgerDayParquet,
    ModelLedgerDayRows,
)


class ProtocolLedgerDayParquet(Protocol):
    def handle(self, request: ModelLedgerDayRows) -> ModelLedgerDayParquet: ...

    def parse(self, data: bytes) -> list[ModelLedgerArchiveRow]: ...
