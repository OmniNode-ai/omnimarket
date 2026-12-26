# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-19661: the declared read-only claim row count of node_database_sweep."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
import yaml

from omnimarket.handlers import declared_row_count
from omnimarket.handlers.declared_row_count import (
    DeclaredRowCountError,
    count_declared_rows,
)
from omnimarket.nodes.node_database_sweep.handlers.handler_database_sweep import (
    DatabaseSweepRequest,
    NodeDatabaseSweep,
)

pytestmark = pytest.mark.unit

_DELIVERY = UUID("0f3a1c52-7d4e-4b6a-9a10-2f8f1d9c4e11")
_CONTRACT = (
    Path(declared_row_count.__file__).parent.parent
    / "nodes"
    / "node_database_sweep"
    / "contract.yaml"
)


class _Cursor:
    def __init__(self, log: list[Any]) -> None:
        self.log = log

    def __enter__(self) -> _Cursor:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def execute(self, statement: Any, params: tuple[str, ...]) -> None:
        self.log.append(("execute", statement, params))

    def fetchone(self) -> tuple[int]:
        return (1,)


class _Connection:
    def __init__(self) -> None:
        self.log: list[Any] = []

    def set_session(self, **kwargs: object) -> None:
        self.log.append(("set_session", kwargs))

    def cursor(self) -> _Cursor:
        return _Cursor(self.log)

    def close(self) -> None:
        self.log.append(("close",))


def _flatten(statement: Any) -> str:
    """Render a psycopg2.sql composable without a live connection."""
    from psycopg2 import sql

    if isinstance(statement, sql.Composed):
        return "".join(_flatten(part) for part in statement.seq)
    if isinstance(statement, sql.Identifier):
        return ".".join(f'"{name}"' for name in statement.strings)
    assert isinstance(statement, sql.SQL)
    return str(statement.string)


def _returning(connection: _Connection) -> Callable[[str], _Connection]:
    def connect(_dsn: str) -> _Connection:
        return connection

    return connect


def _count(connection: _Connection, contract: Path = _CONTRACT) -> int:
    return count_declared_rows(
        contract,
        str(_DELIVERY),
        environ={"OMNINODE_INTERNAL_DB_URL": "postgresql://unit-test"},
        connect=_returning(connection),
    )


def test_counts_only_in_the_contract_declared_schema() -> None:
    connection = _Connection()

    assert _count(connection) == 1

    assert connection.log[0] == ("set_session", {"readonly": True})
    _, statement, params = connection.log[1]
    assert _flatten(statement) == (
        "SELECT count(*) FROM "
        '"omninode_internal"."delegate_skill_command_claims" '
        'WHERE "delivery_id" = %s'
    )
    assert params == (str(_DELIVERY),)
    assert connection.log[-1] == ("close",)


def test_schema_follows_the_owning_contract(tmp_path: Path) -> None:
    """A schema restated in the reader would not move with the declaration."""
    owner = tmp_path / "node_delegate_skill_orchestrator"
    owner.mkdir()
    (owner / "contract.yaml").write_text(
        yaml.safe_dump(
            {
                "db_io": {
                    "db_tables": [
                        {
                            "name": "delegate_skill_command_claims",
                            "schema": "public",
                        }
                    ]
                }
            }
        ),
        encoding="utf-8",
    )
    connection = _Connection()

    count_declared_rows(
        _CONTRACT,
        str(_DELIVERY),
        nodes_dir=tmp_path,
        environ={"OMNINODE_INTERNAL_DB_URL": "postgresql://unit-test"},
        connect=_returning(connection),
    )

    assert '"public"."delegate_skill_command_claims"' in _flatten(connection.log[1][1])


def test_undeclared_table_is_refused_not_counted(tmp_path: Path) -> None:
    with pytest.raises(DeclaredRowCountError):
        count_declared_rows(
            _CONTRACT,
            str(_DELIVERY),
            nodes_dir=tmp_path,
            environ={"OMNINODE_INTERNAL_DB_URL": "postgresql://unit-test"},
            connect=_returning(_Connection()),
        )


def test_unresolved_secret_ref_is_refused() -> None:
    with pytest.raises(DeclaredRowCountError):
        count_declared_rows(
            _CONTRACT,
            str(_DELIVERY),
            environ={},
            connect=_returning(_Connection()),
        )


def test_driver_error_text_is_not_repeated() -> None:
    import psycopg2

    def refuse(dsn: str) -> _Connection:
        raise psycopg2.OperationalError("connection to postgresql://unit-test refused")

    with pytest.raises(DeclaredRowCountError) as raised:
        count_declared_rows(
            _CONTRACT,
            str(_DELIVERY),
            environ={"OMNINODE_INTERNAL_DB_URL": "postgresql://unit-test"},
            connect=refuse,
        )

    assert "unit-test" not in str(raised.value)
    assert "OperationalError" in str(raised.value)


def test_handler_answers_the_count_without_running_the_sweep() -> None:
    asked: list[str] = []

    def psql(query: str, database: str) -> tuple[int, str, str]:
        raise AssertionError("the claim count read runs no sweep query")

    def counter(key: str) -> int:
        asked.append(key)
        return 1

    result = NodeDatabaseSweep(psql_runner=psql, claim_counter=counter).handle(
        DatabaseSweepRequest(claim_delivery_id=_DELIVERY)
    )

    assert asked == [str(_DELIVERY)]
    assert result.claim_row_count == 1
    assert result.status == "healthy"
    assert result.table_results == []
    assert result.migration_results == []


def test_handler_reports_a_failed_read_as_unread_not_zero() -> None:
    def counter(key: str) -> int:
        raise DeclaredRowCountError("OperationalError")

    result = NodeDatabaseSweep(claim_counter=counter).handle(
        DatabaseSweepRequest(claim_delivery_id=_DELIVERY)
    )

    assert result.claim_row_count is None
    assert result.status == "error"
    assert result.claim_read_error == "OperationalError"


def test_delivery_id_is_a_uuid_not_free_text() -> None:
    with pytest.raises(ValueError, match="claim_delivery_id"):
        DatabaseSweepRequest.model_validate({"claim_delivery_id": "x' OR '1'='1"})
