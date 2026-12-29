# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The table-backed conditional store of the fill's rows: the ``floor_fill_state`` table of omnibase_infra.

It implements ``ProtocolFloorStateStore`` over the table migration 113 creates (key ``scope``, sequence column
``version``). The write is one statement: an insert that does nothing when the row exists (version 0 is "no row"), or
an update that lands only when the stored version is the one the writer read. A lost race is a refused write
(``False``), never a lock. A store that cannot be reached or read raises ``FloorFillUnreadableError``: an absent row
answers ``ModelStateRead(None, 0)``, an unreadable store never does.

The columns the runtime adapter derives from the payload (``tenant_id``, ``state``, ``in_flight``) take the
migration's own degraded values (empty, empty, false), as the migration documents for a row written without them.
"""

from __future__ import annotations

import importlib
from collections.abc import Sequence
from contextlib import closing
from typing import Any, Literal

from pydantic import SecretStr

from omnimarket.nodes.node_floor_fill_orchestrator.models.model_floor_fill_store_settings import (
    ModelFloorFillStoreSettings,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.ports import (
    FloorFillUnreadableError,
    ModelStateRead,
)

# psycopg2 ships no type stubs; load it as Any rather than suppress the import.
psycopg2: Any = importlib.import_module("psycopg2")
sql: Any = importlib.import_module("psycopg2.sql")


class PostgresFloorStateStore:
    """Versioned rows in the ``floor_fill_state`` table; one connection per call, so instances share nothing."""

    @classmethod
    def from_values(
        cls,
        *,
        dsn: SecretStr,
        schema_name: str,
        table_name: str,
        connect_timeout_seconds: int,
    ) -> PostgresFloorStateStore:
        """Build the store for a caller that may not import the settings model."""
        return cls(
            ModelFloorFillStoreSettings(
                dsn=dsn,
                schema_name=schema_name,
                table_name=table_name,
                connect_timeout_seconds=connect_timeout_seconds,
            )
        )

    def __init__(self, settings: ModelFloorFillStoreSettings) -> None:
        self._settings = settings
        self._relation = sql.Identifier(settings.schema_name, settings.table_name)

    def _connect(self) -> Any:
        # This class IS the ProtocolFloorStateStore I/O boundary over the table (the connection is its purpose, the DSN
        # and timeout are injected settings), the same sanctioned per-line boundary mark as
        # omnimarket.projection.postgres_sync_database: not a path-allowlist broadening (OMN-23002).
        connection = psycopg2.connect(  # no-contract-check: store boundary, DSN and timeout injected
            self._settings.dsn.get_secret_value(),
            connect_timeout=self._settings.connect_timeout_seconds,
        )
        connection.autocommit = True
        return connection

    @staticmethod
    def _unreadable(error: Exception) -> FloorFillUnreadableError:
        detail = (str(error).strip().splitlines() or [""])[0]
        return FloorFillUnreadableError(
            f"store-unreachable:{type(error).__name__}:{detail}"
        )

    def _update_statement(self) -> Any:
        """The conditional update: it lands only on the version the writer read."""
        return sql.SQL(
            "UPDATE {relation} SET payload = %s::jsonb, version = %s WHERE scope = %s AND version = %s"
        ).format(relation=self._relation)

    def load(self, key: str) -> ModelStateRead:
        try:
            with closing(self._connect()) as connection, connection.cursor() as cursor:
                cursor.execute(
                    sql.SQL(
                        "SELECT payload::text, version FROM {relation} WHERE scope = %s"
                    ).format(relation=self._relation),
                    (key,),
                )
                row = cursor.fetchone()
        except psycopg2.Error as error:
            raise self._unreadable(error) from error
        if row is None:
            return ModelStateRead(payload=None, version=0)
        return ModelStateRead(payload=row[0], version=row[1])

    def load_many(self, keys: Sequence[str]) -> dict[str, ModelStateRead]:
        """The rows of ``keys`` in one query. A read per key opens a connection per key: 3,251 of them took 90 s of a fill pass."""
        try:
            with closing(self._connect()) as connection, connection.cursor() as cursor:
                cursor.execute(
                    sql.SQL(
                        "SELECT scope, payload::text, version FROM {relation} WHERE scope = ANY(%s)"
                    ).format(relation=self._relation),
                    (list(keys),),
                )
                rows = cursor.fetchall()
        except psycopg2.Error as error:
            raise self._unreadable(error) from error
        return {
            scope: ModelStateRead(payload=payload, version=version)
            for scope, payload, version in rows
        }

    def compare_and_set(
        self, key: str, expected_version: int, new_version: int, payload: str
    ) -> bool:
        try:
            with closing(self._connect()) as connection, connection.cursor() as cursor:
                if expected_version == 0:
                    cursor.execute(
                        sql.SQL(
                            "INSERT INTO {relation} (scope, tenant_id, state, in_flight, payload, version) "
                            "VALUES (%s, '', '', FALSE, %s::jsonb, %s) ON CONFLICT (scope) DO NOTHING"
                        ).format(relation=self._relation),
                        (key, payload, new_version),
                    )
                else:
                    cursor.execute(
                        self._update_statement(),
                        (payload, new_version, key, expected_version),
                    )
                return bool(cursor.rowcount == 1)
        except psycopg2.Error as error:
            raise self._unreadable(error) from error

    def load_prefix(self, prefix: str) -> tuple[str, ...]:
        """The payloads of every row whose key starts with ``prefix``, in key order."""
        try:
            with closing(self._connect()) as connection, connection.cursor() as cursor:
                cursor.execute(
                    sql.SQL(
                        "SELECT payload::text FROM {relation} WHERE starts_with(scope, %s) ORDER BY scope"
                    ).format(relation=self._relation),
                    (prefix,),
                )
                rows = cursor.fetchall()
        except psycopg2.Error as error:
            raise self._unreadable(error) from error
        return tuple(row[0] for row in rows)

    def first_act(
        self,
        record_key: str,
        won_payload: str,
        lost_payload: str,
        key: str,
        expected_version: int,
        payload: str | None,
    ) -> Literal["duplicate", "won", "lost"]:
        """One transaction: insert the record if absent, then, only for the inserter, the conditional write.

        The record stores which of the two it was. ``payload`` None writes no row and records the loss.
        """
        with closing(self._connect()) as connection:
            connection.autocommit = False
            try:
                with connection, connection.cursor() as cursor:
                    cursor.execute(
                        sql.SQL(
                            "INSERT INTO {relation} (scope, tenant_id, state, in_flight, payload, version) "
                            "VALUES (%s, '', '', FALSE, %s::jsonb, 1) ON CONFLICT (scope) DO NOTHING"
                        ).format(relation=self._relation),
                        (record_key, lost_payload),
                    )
                    if cursor.rowcount != 1:
                        return "duplicate"
                    if payload is None:
                        return "lost"
                    cursor.execute(
                        self._update_statement(),
                        (payload, expected_version + 1, key, expected_version),
                    )
                    if cursor.rowcount != 1:
                        return "lost"
                    cursor.execute(
                        sql.SQL(
                            "UPDATE {relation} SET payload = %s::jsonb WHERE scope = %s"
                        ).format(relation=self._relation),
                        (won_payload, record_key),
                    )
                    return "won"
            except psycopg2.Error as error:
                raise self._unreadable(error) from error

    def compare_and_set_guarded(
        self,
        key: str,
        expected_version: int,
        payload: str,
        *,
        guard_table: str,
        guard_key_column: str,
        guard_key: str,
        guard_version: int,
    ) -> bool:
        """The conditional write, landing only while another table's row still has ``guard_version``.

        The guard row is locked for the transaction, so a writer of it and this write exclude each other.
        """
        with closing(self._connect()) as connection:
            connection.autocommit = False
            try:
                with connection, connection.cursor() as cursor:
                    cursor.execute(
                        sql.SQL(
                            "SELECT version FROM {table} WHERE {column} = %s FOR UPDATE"
                        ).format(
                            table=sql.Identifier(guard_table),
                            column=sql.Identifier(guard_key_column),
                        ),
                        (guard_key,),
                    )
                    row = cursor.fetchone()
                    if row is None or row[0] != guard_version:
                        return False
                    cursor.execute(
                        self._update_statement(),
                        (payload, expected_version + 1, key, expected_version),
                    )
                    return bool(cursor.rowcount == 1)
            except psycopg2.Error as error:
                raise self._unreadable(error) from error


__all__: list[str] = ["PostgresFloorStateStore"]
