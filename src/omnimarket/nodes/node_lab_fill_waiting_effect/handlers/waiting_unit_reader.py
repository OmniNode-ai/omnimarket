# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read-only boundary: the unit keys whose stored row still waits for a worker (OMN-28431)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Any

from omnimarket.inference.secret_store_resolver import resolve_api_key_loop_safe
from omnimarket.projection.postgres_read_database import connect_read_only

#: The secret the contract declares: the database node_lab_fill_unit_reducer's rows are in.
DSN_REF = "OMNIBASE_INFRA_DB_URL"
#: The table that reducer's contract declares under ``state_io``.
ROWS_RELATION = "lab_fill_workflow_state"


def _connect_declared() -> Any:
    secret = resolve_api_key_loop_safe(DSN_REF, env_var_fallback=DSN_REF)
    if secret is None:
        raise ValueError(f"refused: {DSN_REF} is unresolved, no waiting unit is read")
    return connect_read_only(secret.get_secret_value())


class PostgresWaitingUnitReader:
    """One lazy connection, dropped after a failed read so the next tick opens a new one."""

    def __init__(self, *, connect: Callable[[], Any] | None = None) -> None:
        self._connect = connect or _connect_declared
        self._conn: Any | None = None

    def waiting(self, created_by: datetime) -> tuple[str, ...]:
        """Keys of rows in state ``sent`` that were inserted no later than ``created_by``."""
        if self._conn is None or self._conn.closed:
            self._conn = self._connect()
        try:
            with self._conn.cursor() as cursor:
                cursor.execute(
                    f"SELECT plan_unit_key FROM {ROWS_RELATION} "
                    "WHERE state = %s AND created_at <= %s ORDER BY plan_unit_key",
                    ("sent", created_by),
                )
                return tuple(str(row[0]) for row in cursor.fetchall())
        except Exception:
            connection, self._conn = self._conn, None
            close = getattr(connection, "close", None)
            if close is not None:
                close()
            raise


__all__: list[str] = [
    "DSN_REF",
    "ROWS_RELATION",
    "PostgresWaitingUnitReader",
]
