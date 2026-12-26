# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The seam the host mirror reads the ledger of record through."""

from __future__ import annotations

from datetime import datetime
from typing import Protocol

from pydantic import BaseModel, ConfigDict


class ModelLedgerRow(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    row_id: str
    row_ts: datetime
    raw_row: str


class ModelLedgerRowsPage(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    rows: tuple[ModelLedgerRow, ...]
    next_cursor: str | None
    record_newest_row_ts: datetime | None


class LedgerReadError(RuntimeError):
    """The read of the ledger of record failed; nothing was answered."""


class LedgerReadTimeoutError(LedgerReadError):
    """The read was not answered inside its time bound; the same read may be answered when asked again."""


class ProtocolLedgerRowsReader(Protocol):
    def read_rows(
        self,
        *,
        since: datetime,
        cursor: str | None,
        page_size: int,
        timeout_seconds: float | None = None,
        arrived_since: datetime | None = None,
    ) -> ModelLedgerRowsPage:
        """One page of rows stamped from ``since``, oldest first; with ``arrived_since``, only the rows that reached
        the record at or after it. Raises LedgerReadError on any failure, LedgerReadTimeoutError when the read was
        not answered in time."""
        ...
