# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Open an existing local SQLite store for reading, and only reading (OMN-25070).

A writer killed partway through a transaction leaves a rollback journal next to
the store. SQLite undoes it the next time the store is opened by a connection
that may write; a ``mode=ro`` connection may not, so every ``mode=ro`` read fails
with "attempt to write a readonly database" until something else opens the
file read-write. On 2026-12-03 that kept ``onex dashboard start`` and
``onex dashboard status`` failing on a Mac after the upgrade to 0.0.2.

This opens ``mode=rw`` instead, which recovers such a journal, and keeps the
read a read: ``mode=rw`` never creates a missing file, and ``PRAGMA
query_only`` refuses every statement that would change the store. A writer
still holding its lock is waited for up to ``timeout`` seconds.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

#: Seconds a read waits for a writer that holds the store's lock.
READ_BUSY_TIMEOUT_SECONDS = 10.0


def connect_existing_for_read(
    db_path: Path,
    *,
    timeout: float = READ_BUSY_TIMEOUT_SECONDS,
    row_factory: type[sqlite3.Row] | None = None,
) -> sqlite3.Connection:
    """A connection to the existing store at ``db_path`` that cannot change it.

    Raises :class:`sqlite3.OperationalError` when the store does not exist.
    """
    uri = db_path.resolve().as_uri() + "?mode=rw"
    conn = sqlite3.connect(  # no-contract-check: read-only store boundary
        uri, uri=True, timeout=timeout
    )
    try:
        conn.execute("PRAGMA query_only = ON")
        if row_factory is not None:
            conn.row_factory = row_factory
    except BaseException:
        conn.close()
        raise
    return conn
