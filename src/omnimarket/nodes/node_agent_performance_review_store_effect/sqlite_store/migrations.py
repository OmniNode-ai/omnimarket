# SPDX-FileCopyrightText: 2026 Andrey Zaynulin (migrations 1 through 4)
# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Versioned SQLite schema for the local review store."""

import secrets
import sqlite3
import time

from omnimarket.models.agent_performance_review.model_agent_performance_review_error import (
    EnumAgentPerformanceReviewErrorCode,
)
from omnimarket.nodes.node_agent_performance_review_store_effect.sqlite_store.private_files import (
    store_error,
)

MIGRATION_1 = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    applied_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS jobs (
    review_id TEXT PRIMARY KEY,
    job_token TEXT UNIQUE NOT NULL,
    snapshot TEXT NOT NULL,
    revision INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'pending',
    saved_snapshot TEXT,
    saved_full TEXT,
    saved_at TEXT,
    updated_at TEXT NOT NULL
);
"""

MIGRATION_2 = """
CREATE TABLE IF NOT EXISTS import_provenance (
    source_digest TEXT NOT NULL,
    review_id TEXT NOT NULL,
    recorded_at TEXT NOT NULL,
    imported_at TEXT NOT NULL,
    PRIMARY KEY (source_digest, review_id)
);
"""

MIGRATION_3 = """
CREATE TABLE IF NOT EXISTS runtime_bindings (
    runtime TEXT NOT NULL,
    installation_key TEXT NOT NULL,
    native_chat_key TEXT NOT NULL,
    identity_source TEXT NOT NULL,
    review_id TEXT NOT NULL UNIQUE REFERENCES jobs(review_id),
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    start_source TEXT NOT NULL,
    adapter_version TEXT NOT NULL,
    PRIMARY KEY (runtime, installation_key, native_chat_key)
);
CREATE TABLE IF NOT EXISTS runtime_events (
    event_key TEXT PRIMARY KEY,
    review_id TEXT NOT NULL REFERENCES jobs(review_id),
    turn_key TEXT,
    kind TEXT NOT NULL,
    observed_at_utc TEXT NOT NULL,
    observed_monotonic_ns INTEGER NOT NULL,
    clock_epoch TEXT,
    model_slug TEXT,
    safe_tool_category TEXT,
    tool_key TEXT,
    source TEXT,
    adapter_version TEXT NOT NULL,
    schema_version INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS runtime_events_review_turn
    ON runtime_events(review_id, turn_key, kind);
CREATE TABLE IF NOT EXISTS runtime_turns (
    review_id TEXT NOT NULL REFERENCES jobs(review_id),
    turn_key TEXT NOT NULL,
    first_observed_at TEXT,
    terminal_observed_at TEXT,
    terminal_kind TEXT,
    first_model TEXT,
    last_model TEXT,
    coverage TEXT NOT NULL,
    PRIMARY KEY (review_id, turn_key)
);
CREATE TABLE IF NOT EXISTS runtime_metadata (
    key TEXT PRIMARY KEY,
    value BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS runtime_gaps (
    review_id TEXT NOT NULL REFERENCES jobs(review_id),
    gap_key TEXT NOT NULL,
    count INTEGER NOT NULL DEFAULT 1,
    last_seen_at TEXT NOT NULL,
    PRIMARY KEY (review_id, gap_key)
);
CREATE TABLE IF NOT EXISTS runtime_rating_evidence (
    review_id TEXT PRIMARY KEY REFERENCES jobs(review_id),
    captured_at TEXT NOT NULL,
    event_count INTEGER NOT NULL,
    projection_json TEXT NOT NULL
);
"""

MIGRATION_4 = """
CREATE TABLE IF NOT EXISTS task_records (
    task_id TEXT PRIMARY KEY,
    request_id TEXT UNIQUE NOT NULL,
    task_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS task_events (
    task_id TEXT NOT NULL REFERENCES task_records(task_id),
    event_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    source TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (task_id, event_id)
);
CREATE TABLE IF NOT EXISTS task_reviews (
    task_id TEXT PRIMARY KEY REFERENCES task_records(task_id),
    review_json TEXT NOT NULL,
    recorded_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS task_share_previews (
    preview_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES task_records(task_id),
    payload_json TEXT NOT NULL,
    digest TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS task_setup (
    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
    mode TEXT NOT NULL,
    runtime TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS task_records_status ON task_records(json_extract(task_json, '$.status'));
"""

MIGRATION_5 = """
ALTER TABLE task_records ADD COLUMN review_token TEXT;
CREATE UNIQUE INDEX task_records_review_token ON task_records(review_token);
"""

_MIGRATIONS = (MIGRATION_1, MIGRATION_2, MIGRATION_3, MIGRATION_4, MIGRATION_5)


def _current_version(connection: sqlite3.Connection) -> int:
    if not connection.execute(
        "SELECT 1 FROM sqlite_schema WHERE type = 'table' AND name = 'schema_migrations'"
    ).fetchone():
        return 0
    versions = [
        row[0]
        for row in connection.execute(
            "SELECT version FROM schema_migrations ORDER BY version"
        )
    ]
    if len(versions) > len(_MIGRATIONS) or versions != list(
        range(1, len(versions) + 1)
    ):
        raise sqlite3.DatabaseError("Unsupported review store migration history")
    return len(versions)


def _check_deadline(deadline: float | None) -> None:
    if deadline is not None and time.monotonic() >= deadline:
        raise store_error(EnumAgentPerformanceReviewErrorCode.TIMEOUT)


def apply_migrations(
    connection: sqlite3.Connection, applied_at: str, *, deadline: float | None = None
) -> int:
    """Upgrade an idle connection atomically within the caller's deadline."""
    connection.execute("BEGIN IMMEDIATE")
    try:
        _check_deadline(deadline)
        version = _current_version(connection)
        for number, script in enumerate(_MIGRATIONS[version:], start=version + 1):
            # These fixed migrations have no embedded semicolons. executescript()
            # would commit the open transaction before applying their DDL.
            for statement in script.strip().removesuffix(";").split(";"):
                connection.execute(statement)
            if number == 5:
                rows = connection.execute("SELECT rowid FROM task_records").fetchall()
                for row in rows:
                    _check_deadline(deadline)
                    connection.execute(
                        "UPDATE task_records SET review_token = ? WHERE rowid = ?",
                        (secrets.token_urlsafe(24), row[0]),
                    )
            connection.execute(
                "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                (number, applied_at),
            )
        _check_deadline(deadline)
        connection.execute("COMMIT")
    finally:
        if connection.in_transaction:
            connection.execute("ROLLBACK")
    return len(_MIGRATIONS)
