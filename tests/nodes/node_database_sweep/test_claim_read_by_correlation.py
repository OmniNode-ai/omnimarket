# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-18925 AC58: the claim rows and ledger records of one delegation run.

The database sweep answers, for a correlation id, identifiers, positions and
times only. It never returns what a row or a record holds.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterator
from typing import Any
from uuid import UUID

import psycopg2
import pytest
import yaml
from omnibase_core.enums.enum_database_schema_domain import EnumDatabaseSchemaDomain
from psycopg2 import sql

from omnimarket.handlers.delivery_cache import load_contract
from omnimarket.nodes.node_database_sweep.handlers import handler_database_sweep
from omnimarket.nodes.node_database_sweep.handlers.handler_database_sweep import (
    DatabaseSweepRequest,
    DatabaseSweepResult,
    NodeDatabaseSweep,
)
from omnimarket.projection.relation_domains import NODES_DIR, RelationDeclaration

pytestmark = pytest.mark.unit

_RUN = UUID("fbbc0062-1111-4222-8333-944444444444")
_DELIVERY = "0f3a1c52-7d4e-4b6a-9a10-2f8f1d9c4e11"
_ENVELOPE = "5b0d2c1e-0000-4000-8000-000000000001"
_CLAIMS_DSN = "postgresql://claims-unit-test"
_LEDGER_DSN = "postgresql://ledger-unit-test"
_CONTRACT = NODES_DIR / "node_database_sweep" / "contract.yaml"
_WRITTEN = dt.datetime(2026, 12, 29, 17, 55, 1, tzinfo=dt.UTC)
_SENT = dt.datetime(2026, 12, 29, 17, 55, 0, tzinfo=dt.UTC)

_CLAIMED = "2026-12-29T17:55:02+00:00"
_CLAIM_ROWS: list[tuple[Any, ...]] = [
    (f"reap:{_DELIVERY}", _CLAIMED, True),
    (_DELIVERY, f"{_CLAIMED}#0123456789abcdef", False),
    (f"slot:{_DELIVERY}", f"{_CLAIMED}#fedcba9876543210", True),
    (f"late:{_DELIVERY}:answer", _CLAIMED, True),
    (f"back:{_DELIVERY}:1", None, False),
]
_LEDGER_ROWS: list[tuple[Any, ...]] = [
    ("topic-a", 0, 41, _SENT, _WRITTEN, _ENVELOPE),
    ("topic-b", 3, 7, None, _WRITTEN, None),
]


def _render(statement: Any) -> str:
    """Render a psycopg2.sql composable without a live connection."""
    if isinstance(statement, sql.Composed):
        return "".join(_render(part) for part in statement.seq)
    if isinstance(statement, sql.Identifier):
        return ".".join(f'"{name}"' for name in statement.strings)
    if isinstance(statement, sql.SQL):
        return str(statement.string)
    return str(statement)


class _Cursor:
    def __init__(self, connection: _Connection) -> None:
        self.connection = connection

    def __enter__(self) -> _Cursor:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def execute(self, statement: Any, params: tuple[str, ...]) -> None:
        self.connection.statements.append((_render(statement), params))

    def fetchall(self) -> list[tuple[Any, ...]]:
        return self.connection.rows


class _Connection:
    def __init__(self, rows: list[tuple[Any, ...]]) -> None:
        self.rows = rows
        self.statements: list[tuple[str, tuple[str, ...]]] = []
        self.session: dict[str, object] = {}
        self.closed = False

    def set_session(self, **kwargs: object) -> None:
        self.session.update(kwargs)

    def cursor(self) -> _Cursor:
        return _Cursor(self)

    def close(self) -> None:
        self.closed = True


class _Databases:
    def __init__(
        self,
        claims: list[tuple[Any, ...]],
        ledger: list[tuple[Any, ...]],
        refused: tuple[str, ...] = (),
    ) -> None:
        self.claims = _Connection(claims)
        self.ledger = _Connection(ledger)
        self.refused = refused

    def connect(self, dsn: str) -> _Connection:
        if dsn in self.refused:
            raise psycopg2.OperationalError(f"connection to {dsn} refused")
        return {_CLAIMS_DSN: self.claims, _LEDGER_DSN: self.ledger}[dsn]


@pytest.fixture
def addresses(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OMNINODE_INTERNAL_DB_URL", _CLAIMS_DSN)
    monkeypatch.setenv("OMNIBASE_INFRA_DB_URL", _LEDGER_DSN)


def _sweep(databases: _Databases) -> DatabaseSweepResult:
    def psql(query: str, database: str) -> tuple[int, str, str]:
        raise AssertionError("the run record read runs no sweep query")

    handler = NodeDatabaseSweep(psql_runner=psql, record_connect=databases.connect)
    return handler.handle(DatabaseSweepRequest(claim_correlation_id=_RUN))


@pytest.mark.usefixtures("addresses")
def test_answers_every_claim_row_with_delivery_time_and_answer_held() -> None:
    result = _sweep(_Databases(_CLAIM_ROWS, []))

    assert result.status == "healthy"
    assert result.claim_rows is not None
    assert [
        (r.delivery_id, r.row_kind, r.claimed_at, r.final_answer_held)
        for r in result.claim_rows
    ] == [
        (f"reap:{_DELIVERY}", "reap", _CLAIMED, None),
        (_DELIVERY, "claim", _CLAIMED, False),
        (f"slot:{_DELIVERY}", "slot", _CLAIMED, True),
        (f"late:{_DELIVERY}:answer", "late", _CLAIMED, None),
        (f"back:{_DELIVERY}:1", "back", None, None),
    ]
    assert result.table_results == []
    assert result.migration_results == []


@pytest.mark.usefixtures("addresses")
def test_answers_every_ledger_record_with_position_time_and_envelope() -> None:
    result = _sweep(_Databases([], _LEDGER_ROWS))

    assert result.ledger_records is not None
    assert [r.model_dump() for r in result.ledger_records] == [
        {
            "topic": "topic-a",
            "partition": 0,
            "offset": 41,
            "event_time": _SENT.isoformat(),
            "written_at": _WRITTEN.isoformat(),
            "envelope_id": _ENVELOPE,
        },
        {
            "topic": "topic-b",
            "partition": 3,
            "offset": 7,
            "event_time": None,
            "written_at": _WRITTEN.isoformat(),
            "envelope_id": None,
        },
    ]
    assert result.claim_rows == []


@pytest.mark.usefixtures("addresses")
def test_reads_by_correlation_id_on_read_only_sessions() -> None:
    databases = _Databases(_CLAIM_ROWS, _LEDGER_ROWS)

    _sweep(databases)

    for connection in (databases.claims, databases.ledger):
        assert connection.session == {"readonly": True}
        assert connection.closed


@pytest.mark.usefixtures("addresses")
def test_each_read_sends_exactly_this_statement() -> None:
    """Whole statements: a column, a filter or an order changed in either is red."""
    databases = _Databases(_CLAIM_ROWS, _LEDGER_ROWS)

    _sweep(databases)

    assert databases.claims.statements == [
        (
            "SELECT delivery_id, claimed_at, COALESCE(terminal_json, '') <> '' "
            'FROM "omninode_internal"."delegate_skill_command_claims" '
            'WHERE "correlation_id" = %s ORDER BY claimed_at, delivery_id',
            (str(_RUN),),
        )
    ]
    assert databases.ledger.statements == [
        (
            "SELECT topic, partition, kafka_offset, event_timestamp, "
            'ledger_written_at, envelope_id FROM "public"."event_ledger" '
            'WHERE "correlation_id" = %s '
            "ORDER BY ledger_written_at, topic, partition, kafka_offset",
            (str(_RUN),),
        )
    ]


@pytest.mark.usefixtures("addresses")
def test_an_unread_ledger_is_not_an_empty_one() -> None:
    result = _sweep(_Databases(_CLAIM_ROWS, _LEDGER_ROWS, refused=(_LEDGER_DSN,)))

    assert result.status == "error"
    assert result.ledger_records is None
    assert result.ledger_read_error == "OperationalError"
    assert result.claim_rows is not None
    assert len(result.claim_rows) == len(_CLAIM_ROWS)
    assert result.claim_read_error == ""


@pytest.mark.usefixtures("addresses")
def test_unread_claims_are_not_no_claims() -> None:
    result = _sweep(_Databases(_CLAIM_ROWS, _LEDGER_ROWS, refused=(_CLAIMS_DSN,)))

    assert result.status == "error"
    assert result.claim_rows is None
    assert result.claim_read_error == "OperationalError"
    assert result.ledger_records is not None
    assert len(result.ledger_records) == len(_LEDGER_ROWS)
    assert result.ledger_read_error == ""


@pytest.mark.parametrize("address", ["", "${OMNIBASE_INFRA_DB_URL}"])
def test_a_missing_address_is_named_and_nothing_is_connected(
    monkeypatch: pytest.MonkeyPatch, address: str
) -> None:
    monkeypatch.setenv("OMNINODE_INTERNAL_DB_URL", _CLAIMS_DSN)
    monkeypatch.setenv("OMNIBASE_INFRA_DB_URL", address)

    result = _sweep(_Databases(_CLAIM_ROWS, []))

    assert result.status == "error"
    assert result.ledger_records is None
    assert "OMNIBASE_INFRA_DB_URL" in result.ledger_read_error
    assert result.claim_rows is not None


@pytest.mark.usefixtures("addresses")
def test_a_refused_read_keeps_the_error_code_and_drops_the_message() -> None:
    class _Denied(psycopg2.ProgrammingError):
        pgcode = "42501"

    def connect(dsn: str) -> _Connection:
        raise _Denied(f"permission denied on {dsn}")

    result = NodeDatabaseSweep(record_connect=connect).handle(
        DatabaseSweepRequest(claim_correlation_id=_RUN, dry_run=True)
    )

    assert result.claim_read_error == "_Denied (42501)"
    assert result.ledger_read_error == "_Denied (42501)"
    assert result.dry_run is True


@pytest.mark.usefixtures("addresses")
def test_a_failure_that_is_not_the_drivers_keeps_only_its_class() -> None:
    def connect(dsn: str) -> _Connection:
        raise RuntimeError(f"could not reach {dsn}")

    result = NodeDatabaseSweep(record_connect=connect).handle(
        DatabaseSweepRequest(claim_correlation_id=_RUN)
    )

    assert result.status == "error"
    assert result.claim_read_error == "RuntimeError"
    assert result.ledger_read_error == "RuntimeError"


@pytest.mark.usefixtures("addresses")
def test_with_no_injected_connect_the_shared_read_only_one_is_used(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    databases = _Databases(_CLAIM_ROWS, _LEDGER_ROWS)
    monkeypatch.setattr(handler_database_sweep, "connect_read_only", databases.connect)

    result = NodeDatabaseSweep().handle(DatabaseSweepRequest(claim_correlation_id=_RUN))

    assert result.status == "healthy"
    assert len(databases.claims.statements) == 1
    assert len(databases.ledger.statements) == 1


def _declare(monkeypatch: pytest.MonkeyPatch, old: str, new: str) -> None:
    """Point the reads at the node's declaration with one value changed."""
    declared = yaml.safe_dump(load_contract(_CONTRACT))
    assert old in declared
    changed = yaml.safe_load(declared.replace(old, new))
    monkeypatch.setattr(handler_database_sweep, "load_contract", lambda _: changed)


@pytest.mark.usefixtures("addresses")
def test_an_address_ref_that_is_not_an_env_ref_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ref = "database_url_secret_ref: env:OMNIBASE_INFRA_DB_URL"
    _declare(monkeypatch, ref, ref.replace("env:", ""))

    result = _sweep(_Databases(_CLAIM_ROWS, _LEDGER_ROWS))

    assert result.ledger_records is None
    assert result.ledger_read_error == "no address for OMNIBASE_INFRA_DB_URL"


@pytest.mark.usefixtures("addresses")
def test_a_table_its_owner_does_not_declare_is_not_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _declare(
        monkeypatch,
        "table_owner: node_delegate_skill_orchestrator",
        "table_owner: node_database_sweep",
    )
    databases = _Databases(_CLAIM_ROWS, _LEDGER_ROWS)

    with pytest.raises(ValueError, match="unpack"):
        _sweep(databases)

    assert databases.claims.statements == []


@pytest.mark.usefixtures("addresses")
def test_a_table_name_its_owner_does_not_declare_is_not_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _declare(
        monkeypatch,
        "table: delegate_skill_command_claims",
        "table: another_table",
    )
    databases = _Databases(_CLAIM_ROWS, _LEDGER_ROWS)

    with pytest.raises(ValueError, match="unpack"):
        _sweep(databases)

    assert databases.claims.statements == []


def test_correlation_id_is_a_uuid_not_free_text() -> None:
    with pytest.raises(ValueError, match="claim_correlation_id"):
        DatabaseSweepRequest.model_validate({"claim_correlation_id": "x' OR '1'='1"})


_DECLARED = RelationDeclaration(
    relation="delegate_skill_command_claims",
    node="node_delegate_skill_orchestrator",
    schema="omninode_internal",
    domain=EnumDatabaseSchemaDomain.OMNINODE_INTERNAL,
)


@pytest.fixture
def walks(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[OSError | None]]:
    """A stand-in for the contract walk, from an empty cache.

    Each call appends to the list. An error put in it beforehand is raised by the
    first walk.
    """
    seen: list[OSError | None] = []

    def walk() -> Iterator[RelationDeclaration]:
        if seen and seen[0] is not None:
            error, seen[0] = seen[0], None
            raise error
        seen.append(None)
        yield _DECLARED

    monkeypatch.setattr(
        handler_database_sweep, "iter_contract_relation_declarations", walk
    )
    handler_database_sweep._packaged_relation_declarations.cache_clear()
    yield seen
    handler_database_sweep._packaged_relation_declarations.cache_clear()


@pytest.mark.usefixtures("addresses")
def test_many_claim_reads_walk_the_contracts_once(
    walks: list[OSError | None],
) -> None:
    first = _sweep(_Databases(_CLAIM_ROWS, []))
    second = _sweep(_Databases(_CLAIM_ROWS, []))

    assert first.claim_rows is not None
    assert len(first.claim_rows) == len(_CLAIM_ROWS)
    assert second.claim_rows == first.claim_rows
    assert len(walks) == 1


@pytest.mark.usefixtures("addresses")
def test_a_walk_that_fails_is_not_kept(walks: list[OSError | None]) -> None:
    walks.append(OSError("contract walk failed"))

    with pytest.raises(OSError, match="contract walk failed"):
        _sweep(_Databases(_CLAIM_ROWS, []))
    result = _sweep(_Databases(_CLAIM_ROWS, []))

    assert result.claim_rows is not None
    assert len(result.claim_rows) == len(_CLAIM_ROWS)
