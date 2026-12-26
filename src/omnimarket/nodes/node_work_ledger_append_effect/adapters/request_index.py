# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which rows of the ledger carry which request, kept in the serve's memory (OMN-28167).

Every append first asks whether its request landed before. That question was a text search over the last 100,000
rows for each command: 0.4 to 0.6 s of database time (read 2026-12-25). The serve now reads the ``req=`` cells of
those rows once and then, before each answer, only the rows committed since. It is asked under the ledger's serve
lock, so no other serve commits between the read and the append, and it takes in only what a read returned: rows of
this serve's own open transaction enter it after they are committed.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Iterable


class RequestIndex:
    """The sequences of the rows that carry each request id, over a trailing span of ``span`` sequences."""

    def __init__(self, span: int) -> None:
        self._span = span
        self._by_request: dict[str, list[int]] = {}
        self._order: deque[tuple[int, str]] = deque()
        self.head: int | None = None

    def extend(self, rows: Iterable[tuple[int, Iterable[str]]]) -> None:
        """Take in rows above ``head``, lowest sequence first, each with the request ids its first line carries."""
        for seq, request_ids in rows:
            self.head = seq
            for request_id in set(request_ids):
                self._by_request.setdefault(request_id, []).append(seq)
                self._order.append((seq, request_id))
        floor = (self.head or 0) - self._span
        while self._order and self._order[0][0] <= floor:
            _, request_id = self._order.popleft()
            seqs = self._by_request[request_id]
            seqs.pop(0)
            if not seqs:
                del self._by_request[request_id]

    def sequences(self, request_id: str) -> list[int]:
        return list(self._by_request.get(request_id, ()))


__all__: list[str] = ["RequestIndex"]
