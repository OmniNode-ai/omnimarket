# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Several processes on one real Postgres cannot pass an account's daily limit together (OMN-27099).

The table comes only from the node's own migrations. Each caller is a process with its own
connection, as a worker on another host is.
"""

from __future__ import annotations

import os
from concurrent.futures import ProcessPoolExecutor
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from omnimarket.handlers.container.container_claude_credit import shared_admission
from omnimarket.models.claude_review_budget.model_review_budget_admission import (
    ModelReviewBudgetCommand,
    ModelReviewBudgetDecision,
    ModelReviewBudgetQuote,
)
from omnimarket.models.overlay_documents.model_claude_api_credits_overlay import (
    CREDIT_PERSONA,
    ModelClaudeApiCreditsOverlay,
)
from omnimarket.nodes.node_claude_review_budget_admission_effect.handlers.store_review_budget_postgres import (
    DATABASE_ID_SQL,
    WrongCounterDatabaseError,
)

pytestmark = pytest.mark.integration

DSN_ENV = "OMNINODE_INTERNAL_DB_URL"  # the name the node contract declares
TABLE = "omninode_internal.claude_review_budget_authority"
MIGRATIONS = Path(__file__).resolve().parents[2] / (
    "src/omnimarket/nodes/node_claude_review_budget_admission_effect/migrations"
)
CREDITS = ModelClaudeApiCreditsOverlay.model_validate(
    {
        "month_days": 30,
        "prices": {
            "example-model": {
                "input_usd_per_million": "2",
                "output_usd_per_million": "10",
            }
        },
        "counter": {"connect_timeout_seconds": 5, "lock_timeout_ms": 1500},
        "accounts": {
            "one": {
                "monthly_usd": "30",
                "reserve_usd": "0",
                "cycle_anchor_at": "2026-01-01T00:00:00Z",
                "keys": [{"key_ref": "llm.anthropic.api_key_1"}],
            }
        },
    }
)


def _connect() -> Any:
    import psycopg2

    return psycopg2.connect(os.environ[DSN_ENV], connect_timeout=5)


@pytest.fixture(autouse=True)
def _table(integration_postgres_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(DSN_ENV, integration_postgres_dsn)
    connection = _connect()
    try:
        with connection.cursor() as cursor:
            cursor.execute("CREATE SCHEMA IF NOT EXISTS omninode_internal")
            cursor.execute(
                "DO $$ BEGIN IF NOT EXISTS (SELECT FROM pg_roles "
                "WHERE rolname = 'omninode_runtime') "
                "THEN CREATE ROLE omninode_runtime NOLOGIN; END IF; END $$"
            )
            for sql_file in sorted(MIGRATIONS.glob("*.sql")):
                cursor.execute(sql_file.read_text(encoding="utf-8"))
            cursor.execute(f"UPDATE {TABLE} SET state = '{{}}'::jsonb")
        connection.commit()
    finally:
        connection.close()


def _credits(database: str | None = None) -> ModelClaudeApiCreditsOverlay:
    """The setting, naming the database under test unless ``database`` names another."""
    if database is None:
        connection = _connect()
        try:
            with connection.cursor() as cursor:
                cursor.execute(DATABASE_ID_SQL)
                database = cursor.fetchone()[0]
        finally:
            connection.close()
    assert CREDITS.counter is not None
    return CREDITS.model_copy(
        update={"counter": CREDITS.counter.model_copy(update={"database": database})}
    )


def _reserve(_: int = 0, database: str | None = None) -> ModelReviewBudgetDecision:
    """One caller asks for 0.30 of the account's 1 USD day."""
    credits = _credits(database)
    return shared_admission(credits)(
        ModelReviewBudgetCommand(
            operation="reserve",
            call_id=uuid4(),
            api_key_ref="one",
            model_id="example-model",
            persona_id=CREDIT_PERSONA,
            policy_version=credits.policy().version,
            quote=ModelReviewBudgetQuote(
                model_id="example-model", blocks=(), max_tokens=30_000
            ),
        )
    )


def test_parallel_processes_share_one_daily_limit() -> None:
    with ProcessPoolExecutor(max_workers=8) as pool:
        decisions = list(pool.map(_reserve, range(16)))
    assert [d.admitted for d in decisions].count(True) == 3
    assert {d.reason for d in decisions if not d.admitted} == {"key_day_limit"}
    assert _reserve().key_day_committed_usd == Decimal("0.9")


def test_a_counter_another_caller_holds_too_long_refuses() -> None:
    holder = _connect()
    try:
        with holder.cursor() as cursor:
            cursor.execute(f"SELECT state FROM {TABLE} WHERE singleton FOR UPDATE")
            with pytest.raises(Exception, match="lock timeout"):
                _reserve()
    finally:
        holder.rollback()
        holder.close()
    assert _reserve().admitted


def test_a_counter_on_another_database_refuses_and_counts_nothing() -> None:
    """Two databases are two totals: only the one the setting names may admit a call."""
    named = _credits().counter
    assert named is not None
    assert named.database is not None
    server, name = named.database.split("/", 1)
    for other in (f"{server}/another_database", f"{int(server) + 1}/{name}"):
        with pytest.raises(WrongCounterDatabaseError):
            _reserve(database=other)
    assert _reserve().key_day_committed_usd == Decimal("0.3")


def test_the_runtime_role_can_read_which_database_it_is_on() -> None:
    connection = _connect()
    try:
        with connection.cursor() as cursor:
            cursor.execute("SET ROLE omninode_runtime")
            cursor.execute(DATABASE_ID_SQL)
            assert cursor.fetchone()[0].endswith("/" + connection.info.dbname)
    finally:
        connection.rollback()
        connection.close()


def test_the_identifier_is_the_servers_own_and_this_databases_name() -> None:
    """Both halves come from the connection: a fixed word in either one would let
    two databases pass as one. ``template1`` is on every server."""
    import psycopg2

    connection = psycopg2.connect(
        os.environ[DSN_ENV], dbname="template1", connect_timeout=5
    )
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT system_identifier FROM pg_control_system()")
            server = cursor.fetchone()[0]
            cursor.execute(DATABASE_ID_SQL)
            assert cursor.fetchone()[0] == f"{server}/template1"
    finally:
        connection.close()


def test_a_missing_row_refuses() -> None:
    connection = _connect()
    try:
        with connection.cursor() as cursor:
            cursor.execute(f"DELETE FROM {TABLE}")
        connection.commit()
    finally:
        connection.close()
    with pytest.raises(RuntimeError, match="the migration did not run"):
        _reserve()


def test_the_runtime_role_cannot_add_a_second_row_or_remove_the_counter() -> None:
    import psycopg2.errors

    connection = _connect()
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT privilege_type FROM information_schema.role_table_grants "
                "WHERE grantee = 'omninode_runtime' "
                "AND table_schema = 'omninode_internal' "
                "AND table_name = 'claude_review_budget_authority'"
            )
            assert {row[0] for row in cursor.fetchall()} == {
                "SELECT",
                "INSERT",
                "UPDATE",
            }
            cursor.execute("SET ROLE omninode_runtime")
            for statement, refusal in (
                (
                    f"INSERT INTO {TABLE} (singleton) VALUES (TRUE)",
                    psycopg2.errors.UniqueViolation,
                ),
                (
                    f"INSERT INTO {TABLE} (singleton) VALUES (FALSE)",
                    psycopg2.errors.CheckViolation,
                ),
                (f"DELETE FROM {TABLE}", psycopg2.errors.InsufficientPrivilege),
            ):
                cursor.execute("SAVEPOINT attempt")
                with pytest.raises(refusal):
                    cursor.execute(statement)
                cursor.execute("ROLLBACK TO SAVEPOINT attempt")
    finally:
        connection.rollback()
        connection.close()
