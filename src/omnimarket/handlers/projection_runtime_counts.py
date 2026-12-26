# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read the open command claims and the database connections, read-only (OMN-27589)."""

from __future__ import annotations

import contextlib
import os
from collections.abc import Mapping
from typing import Any

from omnimarket.models.model_runtime_counts_source import ModelRuntimeCountsSource
from omnimarket.projection.postgres_read_database import (
    connect_read_only,
    read_sql_composer,
)

# A claim's own row is keyed by its delivery id; every side row's key carries a
# ':' prefix. A claim is open while neither it nor its terminal slot holds one.
_OPEN_CLAIMS_SQL = """
SELECT count(*)
  FROM {claims} AS claim
 WHERE strpos(claim.delivery_id, ':') = 0
   AND COALESCE(claim.terminal_json, '') = ''
   AND NOT EXISTS (
       SELECT 1 FROM {claims} AS slot
        WHERE slot.delivery_id = %(slot_prefix)s || claim.delivery_id
   )
"""

# datid and application_name are visible to every role; the backend's own
# connection is left out so the read does not count itself.
_CONNECTIONS_SQL = """
SELECT COALESCE(application_name, '') AS application_name, count(*) AS connections
  FROM pg_catalog.pg_stat_activity
 WHERE datid IS NOT NULL
   AND pid <> pg_backend_pid()
 GROUP BY 1
 ORDER BY 1
"""


class RuntimeCountsError(Exception):
    """A count that could not be read: a fixed code and an operator-facing detail."""

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(f"{code}: {detail}")
        self.code = code
        self.detail = detail


class PostgresRuntimeCountsReader:
    """Both counts from the database the contract's ``database_env`` names."""

    def __init__(
        self,
        source: ModelRuntimeCountsSource,
        environ: Mapping[str, str] | None = None,
    ) -> None:
        self._source = source
        self._environ = os.environ if environ is None else environ

    def read(self) -> dict[str, Any]:
        """One read of both counts; raises :class:`RuntimeCountsError`, never a zero."""
        dsn = self._environ.get(self._source.database_env, "").strip()
        if not dsn:
            raise RuntimeCountsError(
                "projection_database_unbound",
                f"{self._source.database_env} is not set",
            )
        sql = read_sql_composer
        claims = sql.Identifier(*self._source.claims_relation.split("."))
        try:
            with (
                contextlib.closing(connect_read_only(dsn)) as connection,
                connection.cursor() as cursor,
            ):
                cursor.execute(
                    "SELECT set_config('statement_timeout', %s, false)",
                    (str(self._source.statement_timeout_ms),),
                )
                cursor.execute(
                    sql.SQL(_OPEN_CLAIMS_SQL).format(claims=claims),
                    {"slot_prefix": self._source.terminal_slot_prefix},
                )
                (open_claims,) = cursor.fetchone()
                cursor.execute(_CONNECTIONS_SQL)
                connections = [
                    {"application_name": name, "connections": count}
                    for name, count in cursor.fetchall()
                ]
        except Exception as exc:
            # The driver's text never reaches the caller: it can name the host.
            raise RuntimeCountsError(
                "runtime_counts_unreadable",
                f"the database read failed: {type(exc).__name__}",
            ) from exc
        return {"open_command_claims": open_claims, "connections": connections}


__all__ = ["PostgresRuntimeCountsReader", "RuntimeCountsError"]
