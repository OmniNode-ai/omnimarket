# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Port of a handler that reads rows of the rolling work ledger from the bus-fed projection (OMN-20547).

The production adapter runs ``node_work_ledger_reader_effect`` under the ledger interpreter; no
implementation of this port opens a ledger file.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol, runtime_checkable

__all__ = [
    "LedgerReadError",
    "ProtocolLedgerOpenClaimsReader",
    "ProtocolLedgerRowsReader",
]


class LedgerReadError(RuntimeError):
    """The rows could not be read: an unset interpreter, a reader not named as moved, a timeout or an unreadable node.

    An unread ledger is never an empty one, so a caller treats this as "unknown", not "no rows".
    """


@runtime_checkable
class ProtocolLedgerRowsReader(Protocol):
    """One named reader's ledger rows of a window, one string per row."""

    def rows(
        self,
        *,
        reader: str,
        window_hours: int,
        kinds: Sequence[str] = (),
        lanes: Sequence[str] = (),
    ) -> tuple[str, ...]:
        """The window's rows of the given row types (every type when ``kinds`` is empty) and lanes (every lane when ``lanes`` is empty); raises LedgerReadError."""

    def open_claims(self, *, reader: str, window_hours: int) -> tuple[str, ...]:
        """The open-claims point query's answer lines (its ``open-claims since=`` heading and one ``OPEN-CLAIM`` line per open CLAIM opened inside the window); raises LedgerReadError."""


@runtime_checkable
class ProtocolLedgerOpenClaimsReader(Protocol):
    """One named reader's open claims, from the projection's open set and not from a fold over rows (OMN-20739)."""

    def open_claims(self, *, reader: str, window_hours: int) -> tuple[str, ...]:
        """The query node's ``open-claims`` answer for claims made in the window, one string per line (a heading, then ``OPEN-CLAIM`` lines); raises LedgerReadError."""
