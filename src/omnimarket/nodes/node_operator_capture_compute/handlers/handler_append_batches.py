# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerAppendBatches: the appends that carry one prompt's ledger rows (OMN-28116).

Pure and deterministic. An append holds a bounded number of bytes. A row that does not fit one
append becomes numbered part rows: its longest cell (the words) is cut, every other cell is
repeated on each part, and a message id takes the part number so two parts never share one. No
character is lost. The rows then go, in order, into as few appends as hold them.
"""

from __future__ import annotations

from omnimarket.models.operator_capture import (
    ModelAppendBatches,
    ModelAppendBatchesRequest,
)


def _part_row(cells: list[str], at: int, words: str, part: int, total: int) -> str:
    """The row with ``words`` in place of cell ``at``, labelled as one part of ``total``."""
    head = [f"{c}-part{part}" if c.startswith("id=") else c for c in cells[:at]]
    return " | ".join([*head, f"part={part}/{total}", words, *cells[at + 1 :]])


def _split(row: str, room_for_row: int) -> tuple[str, ...]:
    if len(row.encode("utf-8")) <= room_for_row:
        return (row,)
    cells = row.split(" | ")
    at = max(range(len(cells)), key=lambda i: len(cells[i]))
    cell = cells[at]
    quote = '"' if len(cell) >= 2 and cell[0] == cell[-1] == '"' else ""
    inner = cell[1:-1] if quote else cell
    # Room is measured with the widest label, so every real part fits.
    widest = _part_row(cells, at, quote * 2, 9999, 9999)
    room = room_for_row - len(widest.encode("utf-8"))
    if room < 4:  # one character is at most four bytes
        raise ValueError("row cannot be split: its other cells leave no room for text")
    chunks: list[list[str]] = [[]]
    used = 0
    for char in inner:
        size = len(char.encode("utf-8"))
        if used + size > room:
            chunks.append([])
            used = 0
        chunks[-1].append(char)
        used += size
    return tuple(
        _part_row(cells, at, f"{quote}{''.join(chunk)}{quote}", n, len(chunks))
        for n, chunk in enumerate(chunks, start=1)
    )


class HandlerAppendBatches:
    """Split the rows that are too long and group them into appends."""

    def handle(self, request: ModelAppendBatchesRequest) -> ModelAppendBatches:
        room_for_row = request.max_bytes - request.row_overhead_bytes
        batches: list[list[str]] = []
        used = 0
        for row in request.rows:
            for part in _split(row, room_for_row):
                size = len(part.encode("utf-8")) + request.row_overhead_bytes
                if not batches or used + size > request.max_bytes:
                    batches.append([])
                    used = 0
                batches[-1].append(part)
                used += size
        return ModelAppendBatches(batches=tuple(tuple(b) for b in batches))


__all__ = ["HandlerAppendBatches"]
