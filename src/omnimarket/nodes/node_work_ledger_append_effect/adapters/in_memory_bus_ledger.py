# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""In-process bus ledger store: the default backend of the post-flip append port (OMN-23154).

A durable backend binds the same port; this one holds the rows of one process, gapless from ``head + 1``.
"""

from __future__ import annotations

import hashlib
import threading
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from uuid import UUID

from omnimarket.handlers.ledger_row_grammar import parse_row
from omnimarket.handlers.work_ledger_fold import parse_stamp
from omnimarket.models.model_lane_open_claim import ModelLaneHistoryFact
from omnimarket.models.work_ledger_append import ModelBusAppend
from omnimarket.nodes.node_work_ledger_append_effect.adapters.database_flip import (
    _blocks,
)
from omnimarket.nodes.node_work_ledger_append_effect.handlers.msg_recipient_check import (
    LANE_ROW_TYPES,
)
from omnimarket.nodes.node_work_ledger_append_effect.protocols.bus_ledger_store import (
    LedgerStoreRecordError,
)


class InMemoryBusLedgerStore:
    def __init__(self, head: int = 0, *, head_row: str | None = None) -> None:
        """``head_row`` is the row the table holds at a pre-seeded ``head`` (the file's last row)."""
        if head < 0:
            raise ValueError("head must not be negative")
        self._seed_head = head
        self._seed_row_id = (
            None
            if head_row is None
            else hashlib.sha256(head_row.strip().encode("utf-8")).hexdigest()
        )
        self._lock = threading.Lock()
        self._step = threading.Lock()
        self._head = head
        self._by_request: dict[UUID, ModelBusAppend] = {}
        self._ordered: list[ModelBusAppend] = []

    @property
    def head(self) -> int:
        with self._lock:
            return self._head

    @contextmanager
    def exclusive(self) -> Iterator[None]:
        with self._step:
            yield

    def lookup(self, request_id: UUID) -> ModelBusAppend | None:
        with self._lock:
            return self._by_request.get(request_id)

    def append(self, request_id: UUID, row_count: int, rows: str) -> ModelBusAppend:
        if row_count < 1:
            raise ValueError("an append lands at least one row")
        with self._lock:
            held = self._by_request.get(request_id)
            if held is not None:
                return held
            seqs = tuple(range(self._head + 1, self._head + 1 + row_count))
            landed = ModelBusAppend(request_id=request_id, rows=rows, ledger_seqs=seqs)
            self._head = seqs[-1]
            self._by_request[request_id] = landed
            self._ordered.append(landed)
            return landed

    def committed_head(self) -> int:
        return self.head

    def row_id_at(self, seq: int) -> str | None:
        if seq == self._seed_head:
            return self._seed_row_id
        for landed_seq, line in self.rows_by_seq():
            if landed_seq == seq:
                return hashlib.sha256(line.strip().encode("utf-8")).hexdigest()
        return None

    def lane_history(self, lanes: Sequence[str]) -> tuple[ModelLaneHistoryFact, ...]:
        """Keep each block intact. Its first line identifies the lane and supplies the time."""
        blocks = self._numbered_blocks()
        try:
            return tuple(
                ModelLaneHistoryFact(
                    text=block, ledger_seq=seq, db_time=parse_stamp(row.stamp)
                )
                for seq, block in blocks
                if (row := parse_row(block.partition("\n")[0]))
                and row.row_type in LANE_ROW_TYPES
                and row.value("lane") in lanes
            )
        except ValueError as exc:
            raise LedgerStoreRecordError from exc

    def holds_cell(self, cell: str) -> bool:
        return any(f" | {cell} | " in f"{line} | " for line in self.text().splitlines())

    def text(self) -> str:
        with self._lock:
            return "".join(
                entry.rows.removesuffix("\n") + "\n" for entry in self._ordered
            )

    def _numbered_blocks(self) -> tuple[tuple[int, str], ...]:
        """Pair sequence numbers with complete rows before filtering or projecting."""
        with self._lock:
            return tuple(
                pair
                for entry in self._ordered
                for pair in zip(entry.ledger_seqs, _blocks(entry.rows), strict=True)
            )

    def rows_by_seq(self) -> tuple[tuple[int, str], ...]:
        """Each row's first line with its sequence, for a projection to fold in."""
        return tuple(
            (seq, block.partition("\n")[0]) for seq, block in self._numbered_blocks()
        )


class InMemoryBusLedgerJudge:
    """In-process judge of the post-flip port: accepts every row, or refuses every row with ``refuse``."""

    def __init__(self, refuse: str | None = None) -> None:
        self._refuse = refuse
        self.judged: list[str] = []

    def refusal(self, rows: str) -> str | None:
        self.judged.append(rows)
        return self._refuse


__all__: list[str] = ["InMemoryBusLedgerJudge", "InMemoryBusLedgerStore"]
