# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The db-standby condition's I/O: its settings from the settings store, and the primary over one read-only login."""

from __future__ import annotations

import importlib
from contextlib import closing
from typing import Any

from omnimarket.inference.secret_store_resolver import resolve_api_key
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_db_standby import (
    ModelDbPrimaryReading,
    ModelDbSlotReading,
    ModelDbStandbySettings,
)
from omnimarket.nodes.node_lab_alarm.overlay import (
    DB_STANDBY_RECORD,
    load_db_standby_settings,
)
from omnimarket.nodes.node_lab_alarm.protocols import DbStandbyUnreadableError

_RECOVERY_SQL = "SELECT pg_is_in_recovery()"
#: ``setting`` is in the unit the row names (MB); -1 is unbounded.
_BOUND_SQL = (
    "SELECT setting, unit FROM pg_settings WHERE name = 'max_slot_wal_keep_size'"
)
_SLOTS_SQL = (
    "SELECT s.slot_name, s.active, s.wal_status, "
    "pg_wal_lsn_diff(pg_current_wal_lsn(), s.restart_lsn)::bigint, "
    "pg_wal_lsn_diff(pg_current_wal_lsn(), r.replay_lsn)::bigint "
    "FROM pg_replication_slots s LEFT JOIN pg_stat_replication r ON r.pid = s.active_pid "
    "ORDER BY s.slot_name"
)
_UNIT_BYTES = {"kB": 1024, "MB": 1024**2, "GB": 1024**3}


class StoreDbStandbySettings:
    """The record read from the settings store."""

    def read(self) -> ModelDbStandbySettings:
        try:
            return load_db_standby_settings()
        except (
            Exception
        ) as exc:  # every failure is one fact: the settings were not read
            raise DbStandbyUnreadableError(
                f"{DB_STANDBY_RECORD}: {type(exc).__name__}"
            ) from None


class PostgresDbPrimaryReader:
    """Three reads on one read-only connection; the password is resolved by reference at the moment of the read."""

    def read(self, settings: ModelDbStandbySettings) -> ModelDbPrimaryReading:
        # psycopg2 ships no type stubs; load it as Any rather than suppress the import.
        psycopg2: Any = importlib.import_module("psycopg2")
        try:
            password = resolve_api_key(settings.password_ref)
            if password is None:
                raise DbStandbyUnreadableError("the password reference is empty")
            with (
                closing(
                    psycopg2.connect(  # no-contract-check: read boundary, every value from the settings store
                        host=settings.host,
                        port=settings.port,
                        dbname=settings.database,
                        user=settings.db_user,
                        password=password.get_secret_value(),
                        connect_timeout=settings.connect_timeout_seconds,
                    )
                ) as connection
            ):
                connection.set_session(readonly=True, autocommit=True)
                with connection.cursor() as cursor:
                    cursor.execute(_RECOVERY_SQL)
                    in_recovery = bool(cursor.fetchone()[0])
                    cursor.execute(_BOUND_SQL)
                    setting, unit = cursor.fetchone()
                    slots: list[Any] = []
                    if not in_recovery:
                        # pg_current_wal_lsn() raises on a standby, so the slots are read on a primary only.
                        cursor.execute(_SLOTS_SQL)
                        slots = cursor.fetchall()
        except DbStandbyUnreadableError:
            raise
        except (
            Exception
        ) as exc:  # the class name only: a driver message can echo the login
            raise DbStandbyUnreadableError(
                f"{settings.host}:{settings.port} as {settings.db_user}: {type(exc).__name__}"
            ) from None
        bound = int(setting)
        return ModelDbPrimaryReading(
            in_recovery=in_recovery,
            slot_wal_keep_bytes=None if bound < 0 else bound * _UNIT_BYTES[unit],
            slots=tuple(
                ModelDbSlotReading(
                    slot_name=name,
                    active=active,
                    wal_status=wal_status,
                    retained_bytes=retained,
                    replay_behind_bytes=replay,
                )
                for name, active, wal_status, retained, replay in slots
            ),
        )


class InMemoryDbStandbySettings:
    def __init__(self, settings: ModelDbStandbySettings | None = None) -> None:
        self._settings = settings

    def read(self) -> ModelDbStandbySettings:
        if self._settings is None:
            raise DbStandbyUnreadableError("no fixture settings")
        return self._settings


class InMemoryDbPrimaryReader:
    def __init__(self, reading: ModelDbPrimaryReading | None = None) -> None:
        self.reading = reading

    def read(self, settings: ModelDbStandbySettings) -> ModelDbPrimaryReading:
        if self.reading is None:
            raise DbStandbyUnreadableError("no fixture primary")
        return self.reading


__all__ = [
    "InMemoryDbPrimaryReader",
    "InMemoryDbStandbySettings",
    "PostgresDbPrimaryReader",
    "StoreDbStandbySettings",
]
