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
    "ProtocolLedgerRepoRowsReader",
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
        ticket: str = "",
        term: str = "",
    ) -> tuple[str, ...]:
        """The window's rows of the given row types (every type when ``kinds`` is empty), lanes (every lane when ``lanes`` is
        empty), ticket and first-line text (any when empty); raises LedgerReadError."""

    def open_claims(self, *, reader: str, window_hours: int) -> tuple[str, ...]:
        """The open-claims point query's answer lines (its ``open-claims since=`` heading and one ``OPEN-CLAIM`` line per open CLAIM opened inside the window); raises LedgerReadError."""


@runtime_checkable
class ProtocolLedgerRepoRowsReader(Protocol):
    """One named reader's ``repo-rows`` read: the pause rows and the rows naming one repository (OMN-20548)."""

    def repo_rows(
        self, *, reader: str, repo: str, window_hours: int
    ) -> tuple[str, ...]:
        """Every row of the answer; raises LedgerReadError for a read that was not answered fresh."""
