# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Atomic migration and recovery checks on real, disposable APR databases."""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from threading import Barrier

import pytest

from omnimarket.models.agent_performance_review.model_agent_performance_review_error import (
    AgentPerformanceReviewError,
)
from omnimarket.models.agent_performance_review.model_agent_performance_review_form import (
    ModelAgentPerformanceReviewStoreOverlay,
)
from omnimarket.nodes.node_agent_performance_review_store_effect.handlers.sqlite_connection_adapter import (
    open_store,
)
from omnimarket.nodes.node_agent_performance_review_store_effect.sqlite_store.migrations import (
    MIGRATION_1,
    MIGRATION_2,
    MIGRATION_3,
    MIGRATION_4,
    apply_migrations,
)

pytestmark = pytest.mark.unit

FIRST_OPEN = "2026-04-10T09:00:00Z"
REOPEN = "2026-04-11T09:00:00Z"
V4 = (MIGRATION_1, MIGRATION_2, MIGRATION_3, MIGRATION_4)


def test_historical_migration_scripts_are_verbatim() -> None:
    # Digests of the four original SQL migrations, in the order they ran.
    assert [hashlib.sha256(script.encode()).hexdigest() for script in V4] == [
        "825ee45a4b10f3a6451fe746204b81649d289811ca6b222a0704211d13b7040e",
        "339471e0d30d25a7bd2c91ce9a818a2aa54ce62362899317b09e9936bcd757c9",
        "182b691ec92b8fcece79fe7fc7109d388bd8591d46bdb645e8acfff6fe5d97dd",
        "fb5aa4565cde971994a02573784e862ff9c3ddcc85c69352c975cec7cdcf22f9",
    ]


def _history(connection: sqlite3.Connection) -> list[tuple[int, str]]:
    return connection.execute(
        "SELECT version, applied_at FROM schema_migrations ORDER BY version"
    ).fetchall()


def test_migrations_tracked_and_rerunnable(tmp_path: Path) -> None:
    database = tmp_path / "apr.sqlite"
    expected = [(version, FIRST_OPEN) for version in range(1, 6)]
    with closing(sqlite3.connect(database, isolation_level=None)) as connection:
        statements: list[str] = []
        connection.set_trace_callback(statements.append)
        assert apply_migrations(connection, FIRST_OPEN) == 5
        transaction = [
            statement.strip().upper()
            for statement in statements
            if statement.strip()
            .upper()
            .startswith(("BEGIN", "COMMIT", "ROLLBACK", "END"))
        ]
        assert transaction == ["BEGIN IMMEDIATE", "COMMIT"]
        assert _history(connection) == expected

    with closing(sqlite3.connect(database, isolation_level=None)) as reopened:
        assert apply_migrations(reopened, REOPEN) == 5
        assert _history(reopened) == expected


def _create_populated_v4(database: Path) -> None:
    """Seed the original five-column task table and its separate stored review."""
    with closing(sqlite3.connect(database, isolation_level=None)) as connection:
        connection.execute("PRAGMA foreign_keys = ON")
        for version, script in enumerate(V4, start=1):
            connection.executescript(script)
            connection.execute(
                "INSERT INTO schema_migrations VALUES (?, ?)", (version, FIRST_OPEN)
            )
        review = {
            "completion": "yes",
            "ratings": {"overall": 4},
            "gap_reasons": [],
            "recorded_at": FIRST_OPEN,
        }
        completed = {
            "event_id": "finish-1",
            "kind": "milestone",
            "source": "agent-reported",
            "data": {
                "result": "Updated the draft",
                "verification": None,
                "interrupted": False,
            },
        }
        for ordinal in (1, 2):
            reviewed = ordinal == 1
            request_id = f"req-{ordinal}"
            task_id = f"task_{ordinal}"
            task = {
                "task_id": task_id,
                "request_id": request_id,
                "title": f"Draft {ordinal}",
                "category": "writing",
                "goal": "Edit the draft",
                "success_criteria": ["Clear summary"],
                "runtime": "Codex",
                "model": "fixture-model",
                "harness": {
                    "mode": "existing",
                    "name": "fixture",
                    "version": "v1",
                    "roles": [],
                    "loops": [],
                    "rules": [],
                    "tools": [],
                    "context_categories": [],
                    "definitions": {},
                },
                "parent_task_id": None,
                "baseline_missing": False,
                "baseline_source": "agent-reported",
                "context": {},
                "status": "reviewed" if reviewed else "in_progress",
                "revision": 2 if reviewed else 1,
                "result": "Updated the draft" if reviewed else None,
                "evidence": [{**completed, "created_at": FIRST_OPEN}]
                if reviewed
                else [],
                "post_review_evidence": [],
                "resources": {},
                "review": review if reviewed else None,
                "created_at": FIRST_OPEN,
                "updated_at": FIRST_OPEN,
            }
            if reviewed:
                task.update(verification=None, reviewed_evidence_count=1)
            connection.execute(
                "INSERT INTO task_records VALUES (?, ?, ?, ?, ?)",
                (task_id, request_id, json.dumps(task), FIRST_OPEN, FIRST_OPEN),
            )
        connection.execute(
            "INSERT INTO task_events VALUES (?, ?, ?, ?, ?, ?)",
            (
                "task_1",
                "finish-1",
                "milestone",
                "agent-reported",
                json.dumps({**completed, "operation": "finish_task"}),
                FIRST_OPEN,
            ),
        )
        connection.execute(
            "INSERT INTO task_reviews VALUES (?, ?, ?)",
            ("task_1", json.dumps(review), FIRST_OPEN),
        )


def _original_rows(connection: sqlite3.Connection) -> tuple[list[tuple[str, ...]], ...]:
    return (
        connection.execute(
            "SELECT task_id, request_id, task_json, created_at, updated_at FROM task_records ORDER BY task_id"
        ).fetchall(),
        connection.execute(
            "SELECT * FROM task_events ORDER BY task_id, event_id"
        ).fetchall(),
        connection.execute("SELECT * FROM task_reviews ORDER BY task_id").fetchall(),
    )


def _tokens(connection: sqlite3.Connection) -> dict[str, str]:
    return dict(connection.execute("SELECT task_id, review_token FROM task_records"))


def test_v4_upgrade_preserves_records_and_issues_one_stable_token_per_task(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    database = tmp_path / "existing.sqlite"
    _create_populated_v4(database)
    lengths: list[int | None] = []
    token_bytes = secrets.token_bytes

    def observe_entropy(nbytes: int | None = None) -> bytes:
        lengths.append(nbytes)
        return token_bytes(nbytes)

    monkeypatch.setattr(secrets, "token_bytes", observe_entropy)
    with closing(sqlite3.connect(database, isolation_level=None)) as connection:
        original = _original_rows(connection)
        history = _history(connection)
        assert apply_migrations(connection, REOPEN) == 5
        assert lengths == [24, 24]
        assert _history(connection) == [*history, (5, REOPEN)]
        assert _original_rows(connection) == original
        tokens = _tokens(connection)
        assert set(tokens) == {"task_1", "task_2"}
        assert len(set(tokens.values())) == 2
        assert all(
            re.fullmatch(r"[A-Za-z0-9_-]{32}", value) for value in tokens.values()
        )
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                "UPDATE task_records SET review_token = ? WHERE task_id = ?",
                (tokens["task_1"], "task_2"),
            )

    with closing(sqlite3.connect(database, isolation_level=None)) as reopened:
        assert apply_migrations(reopened, REOPEN) == 5
        assert lengths == [24, 24]
        assert _tokens(reopened) == tokens
        assert _original_rows(reopened) == original


def test_failed_migration_rolls_back_and_retry_succeeds(tmp_path: Path) -> None:
    database = tmp_path / "failed.sqlite"

    def deny_task_reviews(
        action: int,
        table: str | None,
        _column: str | None,
        _db: str | None,
        _source: str | None,
    ) -> int:
        if action == sqlite3.SQLITE_CREATE_TABLE and table == "task_reviews":
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    with closing(sqlite3.connect(database, isolation_level=None)) as connection:
        connection.set_authorizer(deny_task_reviews)
        with pytest.raises(sqlite3.DatabaseError, match="not authorized"):
            apply_migrations(connection, FIRST_OPEN)
        assert not connection.in_transaction
        assert connection.execute("SELECT name FROM sqlite_schema").fetchall() == []

    with closing(sqlite3.connect(database, isolation_level=None)) as reopened:
        assert apply_migrations(reopened, REOPEN) == 5
        assert _history(reopened) == [(version, REOPEN) for version in range(1, 6)]


def test_v5_tracking_failure_rolls_back_token_backfill_and_schema(
    tmp_path: Path,
) -> None:
    database = tmp_path / "retry-upgrade.sqlite"
    _create_populated_v4(database)
    with closing(sqlite3.connect(database, isolation_level=None)) as connection:
        history = _history(connection)
        original = _original_rows(connection)
        connection.execute("""
            CREATE TRIGGER reject_v5 BEFORE INSERT ON schema_migrations WHEN NEW.version = 5
            BEGIN SELECT RAISE(ABORT, 'injected v5 ledger failure'); END
        """)
        with pytest.raises(sqlite3.IntegrityError, match="injected v5 ledger failure"):
            apply_migrations(connection, REOPEN)
        assert not connection.in_transaction
        assert _history(connection) == history
        assert _original_rows(connection) == original
        assert "review_token" not in {
            row[1] for row in connection.execute("PRAGMA table_info(task_records)")
        }
        connection.execute("DROP TRIGGER reject_v5")
        assert apply_migrations(connection, REOPEN) == 5
        assert _history(connection) == [*history, (5, REOPEN)]
        assert len(set(_tokens(connection).values())) == 2


@pytest.mark.parametrize("existing_v4", [False, True], ids=["cold", "populated-v4"])
def test_concurrent_cold_opens_converge_without_duplicate_migrations(
    tmp_path: Path, existing_v4: bool
) -> None:
    database = tmp_path / "concurrent.sqlite"
    if existing_v4:
        _create_populated_v4(database)
    ready = Barrier(2)

    def migrate(stamp: str) -> tuple[list[tuple[int, str]], dict[str, str]]:
        with closing(
            sqlite3.connect(database, isolation_level=None, timeout=10)
        ) as connection:
            ready.wait(timeout=10)
            assert apply_migrations(connection, stamp) == 5
            return _history(connection), _tokens(connection)

    stamps = ("2026-04-12T09:00:00Z", "2026-04-12T09:00:01Z")
    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = pool.map(migrate, stamps)
    assert first == second
    history, tokens = first
    assert [version for version, _ in history] == [1, 2, 3, 4, 5]
    assert history[-1][1] in stamps
    if existing_v4:
        assert history[:4] == [(version, FIRST_OPEN) for version in range(1, 5)]
        assert len(set(tokens.values())) == 2
    else:
        assert len({stamp for _, stamp in history}) == 1
        assert tokens == {}


@pytest.mark.parametrize("unsupported", ["gap", "newer"])
def test_unsupported_ledger_leaves_existing_data_untouched(
    tmp_path: Path, unsupported: str
) -> None:
    database = tmp_path / "unsupported.sqlite"
    _create_populated_v4(database)
    with closing(sqlite3.connect(database, isolation_level=None)) as connection:
        assert apply_migrations(connection, REOPEN) == 5
        if unsupported == "gap":
            connection.execute("DELETE FROM schema_migrations WHERE version = 3")
        else:
            connection.execute("INSERT INTO schema_migrations VALUES (6, ?)", (REOPEN,))
        original = _original_rows(connection)
        history = _history(connection)
        tokens = _tokens(connection)
        with pytest.raises(sqlite3.DatabaseError):
            apply_migrations(connection, REOPEN)
        assert not connection.in_transaction
        assert _original_rows(connection) == original
        assert _history(connection) == history
        assert _tokens(connection) == tokens


def test_v5_issues_tokens_for_v4_rows_with_null_text_primary_keys(
    tmp_path: Path,
) -> None:
    database = tmp_path / "null-keys.sqlite"
    _create_populated_v4(database)
    with closing(sqlite3.connect(database, isolation_level=None)) as connection:
        # Historical SQLite rowid tables allow multiple NULL values in a TEXT PRIMARY KEY.
        connection.executemany(
            "INSERT INTO task_records VALUES (NULL, ?, '{}', ?, ?)",
            [
                (request_id, FIRST_OPEN, FIRST_OPEN)
                for request_id in ("null-1", "null-2")
            ],
        )
        assert apply_migrations(connection, REOPEN) == 5
        rows = connection.execute(
            "SELECT review_token FROM task_records WHERE task_id IS NULL"
        ).fetchall()
        assert len(rows) == 2
        assert len(set(rows)) == 2
        assert all(re.fullmatch(r"[A-Za-z0-9_-]{32}", token) for (token,) in rows)


def test_call_expiring_during_v4_upgrade_preserves_original_rows_and_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    database = tmp_path / "agent_performance_review.sqlite"
    _create_populated_v4(database)
    overlay = ModelAgentPerformanceReviewStoreOverlay(
        data_dir=tmp_path, sqlite_busy_timeout_ms=1000
    )
    with closing(sqlite3.connect(database)) as db:
        original = _original_rows(db)
        history = _history(db)

    clock = time.monotonic()
    deadline = clock + 1
    mint = secrets.token_urlsafe

    def expire_while_backfilling(nbytes: int) -> str:
        nonlocal clock
        token = mint(nbytes)
        clock = deadline + 1
        return token

    with monkeypatch.context() as patch:
        patch.setattr(time, "monotonic", lambda: clock)
        patch.setattr(secrets, "token_urlsafe", expire_while_backfilling)
        with (
            pytest.raises(AgentPerformanceReviewError) as failure,
            open_store(overlay, REOPEN, deadline=deadline),
        ):
            pytest.fail("The store opened after its deadline")
    assert failure.value.error.code == "timeout"
    with closing(sqlite3.connect(database)) as db:
        assert _history(db) == history
        assert _original_rows(db) == original
        assert "review_token" not in {
            row[1] for row in db.execute("PRAGMA table_info(task_records)")
        }
    with open_store(overlay, REOPEN) as db:
        assert len(_tokens(db)) == 2
