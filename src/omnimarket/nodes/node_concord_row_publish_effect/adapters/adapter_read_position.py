# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The read position: the rows already published, kept on disk so a restart publishes none of them again.

A row is recorded by its key rather than by a high-water mark: a key stays right when the vendor rebuilds a table
in a migration and when a text key sorts below one already read.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path


class ReadPositionStore:
    """One SQLite file of ``(store_id, table, row_key)``."""

    def __init__(self, path: Path) -> None:
        self._path = path

    def _connect(self) -> sqlite3.Connection:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self._path)
        db.execute(
            "CREATE TABLE IF NOT EXISTS published (store_id TEXT NOT NULL, table_name TEXT NOT NULL,"
            " row_key TEXT NOT NULL, PRIMARY KEY (store_id, table_name, row_key))"
        )
        return db

    def seen(self, store_id: str) -> set[tuple[str, str]]:
        with closing(self._connect()) as db:
            return {
                (table, key)
                for table, key in db.execute(
                    "SELECT table_name, row_key FROM published WHERE store_id = ?",
                    (store_id,),
                )
            }

    def mark(self, store_id: str, table: str, row_key: str) -> None:
        """Record one row, committed before the next is published."""
        with closing(self._connect()) as db, db:
            db.execute(
                "INSERT OR IGNORE INTO published VALUES (?, ?, ?)",
                (store_id, table, row_key),
            )


__all__ = ["ReadPositionStore"]
