# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The port of the ledger of record after the flip: rows with a gapless ledger_seq, deduplicated by request (OMN-23154)."""

from __future__ import annotations

from collections.abc import Sequence
from contextlib import AbstractContextManager
from typing import Protocol
from uuid import UUID

from omnimarket.models.model_lane_open_claim import ModelLaneHistoryFact
from omnimarket.models.work_ledger_append import ModelBusAppend


class LedgerStoreUnavailableError(RuntimeError):
    """The ledger of record did not answer; nothing is known to be wrong with the rows, so the writer retries.

    A request whose commit was cut off is looked up by its request id on the retry, so it lands once."""


class LedgerStoreConnectionLostError(LedgerStoreUnavailableError):
    """The connection that held the ledger dropped mid-step, taking the lock and anything uncommitted with it.

    Whether a commit that was under way landed is not known, so the step is run again from its lookup."""


class LedgerStoreRecordError(ValueError):
    """A stored record cannot be read as a fact; the original exception is its cause."""


class ProtocolBusLedgerStore(Protocol):
    """What the serve appends to once it has stopped appending to the file."""

    def exclusive(self) -> AbstractContextManager[None]:
        """Hold the ledger for one check-then-append step, against every other serve of it.

        The next :meth:`append` commits and lets the ledger go; leaving the block without one changes nothing.
        A holder that dies lets it go too, and can land nothing afterwards."""
        ...

    def lookup(self, request_id: UUID) -> ModelBusAppend | None:
        """The rows this request already landed, or None."""
        ...

    def append(self, request_id: UUID, row_count: int, rows: str) -> ModelBusAppend:
        """Land ``rows`` (``row_count`` rows) once per request id and give each row the next ledger_seq.

        A second call with the same request id returns the first call's record and lands nothing."""
        ...

    def text(self) -> str:
        """Every row the store holds, in sequence order, as ledger text."""
        ...

    def lane_history(self, lanes: Sequence[str]) -> tuple[ModelLaneHistoryFact, ...]:
        """Read whole CLAIM and TERMINAL rows for the lanes, without a window.

        No order is promised. Each store keeps its own order: the database gives
        time, then sequence; the in-memory store gives append order. A caller
        that needs an order sorts for itself. A record that cannot be read as a
        fact raises LedgerStoreRecordError, a ValueError. A database that cannot
        answer raises LedgerStoreUnavailableError.
        """
        ...

    def holds_cell(self, cell: str) -> bool:
        """True when a row the store holds carries ``cell`` as a whole pipe cell."""
        ...

    def committed_head(self) -> int:
        """The highest committed ledger_seq (0 for an empty ledger): the handover's fence_seq."""
        ...

    def row_id_at(self, seq: int) -> str | None:
        """The row id (sha256 of the trimmed row) held at ``seq``, or None when no row is held there."""
        ...


class ProtocolBusLedgerJudge(Protocol):
    """The judge of the database-only write path: the file judge's guards, on the database's rows (OMN-19609)."""

    def refusal(self, rows: str) -> str | None:
        """The refusal for appending ``rows`` (stamped as they will land), or None when accepted."""
        ...


class ProtocolBusAcceptedSink(Protocol):
    """Takes each request the database accepted, after it is committed (the row events)."""

    def accepted(self, landed: ModelBusAppend) -> None: ...


__all__: list[str] = [
    "LedgerStoreConnectionLostError",
    "LedgerStoreRecordError",
    "LedgerStoreUnavailableError",
    "ProtocolBusAcceptedSink",
    "ProtocolBusLedgerJudge",
    "ProtocolBusLedgerStore",
]
