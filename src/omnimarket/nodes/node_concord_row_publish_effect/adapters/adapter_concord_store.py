# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read the rows of a Concord store (the vendor's SQLite file) without changing them.

The store is opened through the shared read boundary: every statement that would change it is refused, and a
journal left by a writer that was killed is rolled back so the store stays readable.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from omnimarket.handlers.adapter_sqlite_existing_read import connect_existing_for_read

# The store's tables that hold work and messages. The first two are required; the rest are read when the store's
# schema has them.
_TABLES: tuple[tuple[str, Literal["work", "message"]], ...] = (
    ("tasks", "work"),
    ("task_updates", "work"),
    ("handoffs", "work"),
    ("reviews", "work"),
    ("agent_messages", "message"),
)
_REQUIRED = ("tasks", "agent_messages")


class ConcordStoreError(RuntimeError):
    """The store cannot be read: it is missing, unreadable or not a Concord store."""


@dataclass(frozen=True)
class ConcordRow:
    table: str
    row_kind: Literal["work", "message"]
    row_key: str
    row: dict[str, str | int | float | None]


class ConcordStoreReader:
    """The rows of one store that the caller has not seen. A row is named by its table's primary key."""

    def __init__(self, path: Path) -> None:
        self._path = path

    @contextmanager
    def _open(self) -> Iterator[sqlite3.Connection]:
        if not self._path.is_file():
            raise ConcordStoreError(f"no store file at {self._path}")
        try:
            with closing(
                connect_existing_for_read(self._path, row_factory=sqlite3.Row)
            ) as db:
                db.execute("BEGIN")
                yield db
        except sqlite3.Error as exc:
            raise ConcordStoreError(
                f"the store at {self._path} cannot be read: {exc}"
            ) from exc

    def new_rows(self, seen: set[tuple[str, str]]) -> list[ConcordRow]:
        """Every row whose ``(table, row_key)`` is not in ``seen``, oldest first."""
        found: list[ConcordRow] = []
        with self._open() as db:
            present = {
                name
                for (name,) in db.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                )
            }
            absent = [name for name in _REQUIRED if name not in present]
            if absent:
                raise ConcordStoreError(
                    f"the store at {self._path} holds no table {', '.join(absent)}"
                )
            for table, row_kind in _TABLES:
                if table not in present:
                    continue
                info = db.execute(f"PRAGMA table_info({table})").fetchall()
                key = [
                    c["name"] for c in sorted(info, key=lambda c: c["pk"]) if c["pk"]
                ]
                if not key:
                    raise ConcordStoreError(f"table {table} has no primary key")
                columns = ", ".join(key)
                where = " AND ".join(f"{name} = ?" for name in key)
                for named in db.execute(f"SELECT {columns} FROM {table}").fetchall():
                    values = tuple(named)
                    row_key = json.dumps(list(values))
                    if (table, row_key) in seen:
                        continue
                    row = db.execute(
                        f"SELECT * FROM {table} WHERE {where}", values
                    ).fetchone()
                    found.append(ConcordRow(table, row_kind, row_key, dict(row)))
        return sorted(found, key=lambda r: str(r.row.get("created_at") or ""))


__all__ = ["ConcordRow", "ConcordStoreError", "ConcordStoreReader"]
