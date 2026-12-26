# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The review budget authority's state on Postgres, shared by every host and pod (OMN-27099).

One row holds the state. A transition locks that row (``SELECT ... FOR UPDATE``), reduces
and commits, so callers are decided one at a time on the committed state wherever they
run. The transition's time is the database's own clock, read after the lock is held, so
two hosts with different clocks agree on the day and never go back in time. A missing
row, an unreachable database or a lock that is not given in time raises: no grant.

Two databases are two totals, and each would allow the whole limit. So the caller names
the one database that counts, and a connection to any other raises before it is read.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from datetime import datetime
from typing import Any

from omnimarket.models.claude_review_budget.model_review_budget_admission import (
    ModelReviewBudgetReduction,
    ModelReviewBudgetState,
)

Connect = Callable[[], Any]

#: Which database a connection is on: the server's own identifier and the database's name.
DATABASE_ID_SQL = (
    "SELECT system_identifier::text || '/' || current_database() "
    "FROM pg_control_system()"
)


class WrongCounterDatabaseError(RuntimeError):
    """The connection is on a database other than the one the setting names."""


def postgres_connector(dsn: str, *, connect_timeout_seconds: int) -> Connect:
    """The connector of this effect's store: each call opens one connection to ``dsn``."""

    def connect() -> Any:
        import psycopg2

        return psycopg2.connect(dsn, connect_timeout=connect_timeout_seconds)

    return connect


class PostgresReviewBudgetStore:
    """``ProtocolReviewBudgetStore`` on the ``claude_review_budget_authority`` row."""

    def __init__(
        self, connect: Connect, *, lock_timeout_ms: int, database: str
    ) -> None:
        self._connect = connect
        self._lock_timeout_ms = lock_timeout_ms
        self._database = database
        self._read = threading.local()

    def clock(self) -> datetime:
        """The database time of the transaction this thread is in."""
        as_of: datetime | None = getattr(self._read, "as_of", None)
        if as_of is None:
            raise RuntimeError("the budget clock is read inside a transaction only")
        return as_of

    def transact(
        self, reduce: Callable[[ModelReviewBudgetState], ModelReviewBudgetReduction]
    ) -> ModelReviewBudgetReduction:
        connection = self._connect()
        try:
            with connection.cursor() as cursor:
                cursor.execute(DATABASE_ID_SQL)
                found = cursor.fetchone()[0]
                if found != self._database:
                    raise WrongCounterDatabaseError(
                        f"the counter is {self._database}, this connection is on {found}"
                    )
                cursor.execute(
                    "SELECT set_config('lock_timeout', %s, true)",
                    (f"{self._lock_timeout_ms}ms",),
                )
                cursor.execute(
                    "SELECT state FROM omninode_internal.claude_review_budget_authority "
                    "WHERE singleton FOR UPDATE"
                )
                row = cursor.fetchone()
                if row is None:
                    raise RuntimeError(
                        "claude_review_budget_authority has no row: the migration did not run"
                    )
                raw = row[0] if isinstance(row[0], str) else json.dumps(row[0])
                cursor.execute("SELECT clock_timestamp()")
                self._read.as_of = cursor.fetchone()[0]
                reduced = reduce(ModelReviewBudgetState.model_validate_json(raw))
                cursor.execute(
                    "UPDATE omninode_internal.claude_review_budget_authority "
                    "SET state = %s::jsonb, updated_at = clock_timestamp() WHERE singleton",
                    (reduced.state.model_dump_json(),),
                )
            connection.commit()
            return reduced
        except BaseException:
            connection.rollback()
            raise
        finally:
            self._read.as_of = None
            connection.close()


__all__ = [
    "DATABASE_ID_SQL",
    "Connect",
    "PostgresReviewBudgetStore",
    "WrongCounterDatabaseError",
    "postgres_connector",
]
