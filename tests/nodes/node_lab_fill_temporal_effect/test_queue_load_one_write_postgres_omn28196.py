# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The one-write cases of queue-load on the table-backed store, in a schema of its own per store."""

from __future__ import annotations

import importlib
import threading
import uuid
from collections.abc import Iterator
from contextlib import closing
from typing import Any

import pytest

from omnimarket.handlers.floor_fill_state_store_postgres import PostgresFloorStateStore
from omnimarket.nodes.node_floor_fill_orchestrator.tests.test_floor_fill_postgres_store import (
    _TABLE_DDL,
    _settings,
    schema_dsn,
)
from tests.nodes.node_lab_fill_temporal_effect.test_queue_load_one_write_omn28196 import (
    Stores,
    _race_writers,
    doors,
    test_delivers_corrected_one_write_a_held_load_beside_a_stalled_load_keeps_hold_and_list,
    test_delivers_corrected_one_write_a_killed_held_load_run_again_answers_what_is_stored,
    test_delivers_corrected_one_write_any_row_written_meanwhile_is_read_again,
    test_delivers_corrected_one_write_group_with_one_stale_row_writes_nothing,
    test_delivers_corrected_one_write_killed_at_any_call_then_loaded_again,
    test_delivers_corrected_one_write_load_truth_claimed_delayed_job_keeps_its_delay,
    test_delivers_corrected_one_write_load_truth_table,
    test_delivers_corrected_one_write_stalled_load_leaves_one_whole_job,
    test_delivers_corrected_one_write_two_loads_of_two_jobs_in_opposite_order_end,
    test_delivers_corrected_one_write_unknown_outcome_is_decided_by_the_next_read,
)

# psycopg2 ships no type stubs; load it as Any.
psycopg2: Any = importlib.import_module("psycopg2")
sql: Any = importlib.import_module("psycopg2.sql")

pytestmark = pytest.mark.integration

__all__ = [
    "doors",
    "schema_dsn",
    "test_delivers_corrected_one_write_a_held_load_beside_a_stalled_load_keeps_hold_and_list",
    "test_delivers_corrected_one_write_a_killed_held_load_run_again_answers_what_is_stored",
    "test_delivers_corrected_one_write_any_row_written_meanwhile_is_read_again",
    "test_delivers_corrected_one_write_group_with_one_stale_row_writes_nothing",
    "test_delivers_corrected_one_write_killed_at_any_call_then_loaded_again",
    "test_delivers_corrected_one_write_load_truth_claimed_delayed_job_keeps_its_delay",
    "test_delivers_corrected_one_write_load_truth_table",
    "test_delivers_corrected_one_write_stalled_load_leaves_one_whole_job",
    "test_delivers_corrected_one_write_two_loads_of_two_jobs_in_opposite_order_end",
    "test_delivers_corrected_one_write_unknown_outcome_is_decided_by_the_next_read",
]


@pytest.fixture
def new_store(schema_dsn: tuple[str, str]) -> Iterator[Stores]:
    """A fresh table in a schema of its own per store, dropped when the case ends."""
    dsn, _ = schema_dsn
    made: list[str] = []

    def run(statement: Any) -> None:
        with closing(psycopg2.connect(dsn)) as admin:
            admin.autocommit = True
            with admin.cursor() as cursor:
                cursor.execute(statement)

    def store() -> PostgresFloorStateStore:
        name = f"ow_{uuid.uuid4().hex[:12]}"
        run(sql.SQL("CREATE SCHEMA {s}").format(s=sql.Identifier(name)))
        made.append(name)
        relation = sql.Identifier(name, "floor_fill_state")
        run(sql.SQL(_TABLE_DDL).format(relation=relation))
        return PostgresFloorStateStore(_settings(dsn, name))

    yield store
    for name in made:
        run(sql.SQL("DROP SCHEMA {s} CASCADE").format(s=sql.Identifier(name)))


@pytest.fixture
def group_store(new_store: Stores) -> Any:
    return new_store()


WRITTEN = ("a-", "z-")


class _Recorded(PostgresFloorStateStore):
    """Keeps the key of every statement, in the order the connection ran them."""

    keys: list[str]
    together: threading.Barrier | None = None

    def _connect(self) -> Any:
        connection = super()._connect()
        keys = self.keys
        together = self.together

        class Cursor:
            def __init__(self) -> None:
                self._cursor = connection.cursor()

            def __enter__(self) -> Cursor:
                return self

            def __exit__(self, *_: object) -> None:
                self._cursor.close()

            def execute(self, statement: Any, values: Any) -> None:
                if any(verb in repr(statement) for verb in ("INSERT", "UPDATE")):
                    if not keys and together is not None:
                        together.wait()
                    keys.append(next(v for v in values if str(v).startswith(WRITTEN)))
                self._cursor.execute(statement, values)

            def __getattr__(self, name: str) -> Any:
                return getattr(self._cursor, name)

        class Connection:
            def __setattr__(self, name: str, value: Any) -> None:
                setattr(connection, name, value)

            def cursor(self) -> Cursor:
                return Cursor()

            def __getattr__(self, name: str) -> Any:
                return getattr(connection, name)

        return Connection()


def test_delivers_corrected_one_write_two_group_writers_take_rows_in_key_order(
    new_store: Stores,
) -> None:
    store = new_store()
    for key in ("a-one", "a-two", "z-1", "z-2"):
        assert store.compare_and_set(key, 0, 1, '{"v": 1}')
    writers = [_Recorded(store._settings), _Recorded(store._settings)]
    together = threading.Barrier(2, timeout=10)
    for writer in writers:
        writer.keys = []
        writer.together = together
    _race_writers(*writers)
    for writer, own in zip(writers, ("a-one", "a-two"), strict=True):
        assert writer.keys == [own, "z-1", "z-2"][: len(writer.keys)]
        assert len(writer.keys) >= 2
