# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The read position: the rows already published, kept on disk so a restart publishes none of them again.

A row is recorded by its key rather than by a high-water mark: a key stays right when the vendor rebuilds a table
in a migration and when a text key sorts below one already read.
"""

from __future__ import annotations

import json
import os
from pathlib import Path


class ReadPositionStore:
    """An append-only file of one JSON ``[store_id, table, row_key]`` record per line.

    A record counts once its newline is on disk. A record cut short by a crash is ignored, so that row is
    published again under the same event id.
    """

    def __init__(self, path: Path) -> None:
        self._path = path

    def _read(self) -> bytes:
        try:
            return self._path.read_bytes()
        except FileNotFoundError:
            return b""

    def seen(self, store_id: str) -> set[tuple[str, str]]:
        found: set[tuple[str, str]] = set()
        # The piece after the last newline is empty or an unfinished record.
        for line in self._read().split(b"\n")[:-1]:
            try:
                recorded_store, table, row_key = json.loads(line)
            except ValueError:
                continue
            if recorded_store == store_id:
                found.add((table, row_key))
        return found

    def mark(self, store_id: str, table: str, row_key: str) -> None:
        """Record one row, on disk before the next is published."""
        self._path.parent.mkdir(parents=True, exist_ok=True)
        record = json.dumps([store_id, table, row_key]).encode("utf-8") + b"\n"
        with self._path.open("a+b") as handle:
            if handle.tell():
                handle.seek(-1, os.SEEK_END)
                if handle.read(1) != b"\n":
                    record = b"\n" + record
            handle.write(record)
            handle.flush()
            os.fsync(handle.fileno())


__all__ = ["ReadPositionStore"]
