# SPDX-FileCopyrightText: 2026 Andrey Zaynulin
# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Manage local SQLite connections for agent performance reviews."""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager, suppress
from pathlib import Path

from omnimarket.models.agent_performance_review.model_agent_performance_review_error import (
    AgentPerformanceReviewError,
    EnumAgentPerformanceReviewErrorCode,
)
from omnimarket.models.agent_performance_review.model_agent_performance_review_form import (
    ModelAgentPerformanceReviewStoreOverlay,
)
from omnimarket.nodes.node_agent_performance_review_store_effect.sqlite_store.migrations import (
    apply_migrations,
)
from omnimarket.nodes.node_agent_performance_review_store_effect.sqlite_store.private_files import (
    ensure_private_directory,
    initialization_lock,
    prepare_database,
    secure_database_files,
    store_error,
)


def _busy_timeout_ms(configured_ms: int, deadline: float | None) -> int:
    if deadline is None:
        return configured_ms
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise store_error(EnumAgentPerformanceReviewErrorCode.TIMEOUT)
    return int(min(configured_ms, remaining * 1000))


def _sqlite_lock_error(error: sqlite3.Error) -> bool:
    # Extended SQLite result codes retain their primary code in the low byte.
    return getattr(error, "sqlite_errorcode", 0) & 0xFF in (
        sqlite3.SQLITE_BUSY,
        sqlite3.SQLITE_LOCKED,
    )


def _configure_store(
    connection: sqlite3.Connection,
    configured_ms: int,
    deadline: float | None,
    applied_at: str,
) -> None:
    connection.row_factory = sqlite3.Row
    if connection.execute("PRAGMA journal_mode=WAL").fetchone()[0] != "wal":
        raise store_error()
    connection.execute("PRAGMA synchronous=NORMAL")
    connection.execute("PRAGMA foreign_keys=ON")
    timeout_ms = _busy_timeout_ms(configured_ms, deadline)
    connection.execute(f"PRAGMA busy_timeout={timeout_ms}")
    apply_migrations(connection, applied_at, deadline=deadline)


def _checkpoint_if_idle(connection: sqlite3.Connection) -> None:
    if connection.in_transaction:
        return
    try:
        connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
    except sqlite3.Error as error:
        if not _sqlite_lock_error(error):
            raise


def _close_store(
    connection: sqlite3.Connection,
    db_path: Path,
    timeout_ms: int,
    deadline: float | None,
) -> None:
    lock_deadline = time.monotonic() + timeout_ms / 1000
    if deadline is not None:
        lock_deadline = min(lock_deadline, deadline)
    try:
        with ExitStack() as locks:
            try:
                connection.execute("PRAGMA busy_timeout=0")
                try:
                    locks.enter_context(
                        initialization_lock(
                            db_path.parent, lock_deadline, try_once_on_expiry=True
                        )
                    )
                except AgentPerformanceReviewError as error:
                    if error.error.code != EnumAgentPerformanceReviewErrorCode.TIMEOUT:
                        raise
                    # Skip optional checkpointing when another opener holds the lock.
                    # The caller's operation may already have committed.
                else:
                    _checkpoint_if_idle(connection)
            finally:
                connection.close()
                secure_database_files(db_path)
    except (OSError, sqlite3.Error):
        raise store_error() from None


@contextmanager
def open_store(
    overlay: ModelAgentPerformanceReviewStoreOverlay,
    applied_at: str,
    *,
    deadline: float | None = None,
) -> Iterator[sqlite3.Connection]:
    """Open the private store, holding the directory lock only for setup and close."""
    db_path = overlay.data_dir / "agent_performance_review.sqlite"
    configured_ms = overlay.sqlite_busy_timeout_ms
    connection: sqlite3.Connection | None = None
    completed = False
    try:
        try:
            lock_deadline = time.monotonic() + configured_ms / 1000
            if deadline is not None:
                lock_deadline = min(deadline, lock_deadline)
            _busy_timeout_ms(configured_ms, deadline)
            ensure_private_directory(overlay.data_dir)
            with initialization_lock(overlay.data_dir, lock_deadline):
                ensure_private_directory(overlay.data_dir)
                prepare_database(db_path)
                timeout_ms = _busy_timeout_ms(configured_ms, deadline)
                connection = (
                    sqlite3.connect(  # no-contract-check: injected APR store boundary
                        db_path,
                        isolation_level=None,
                        timeout=timeout_ms / 1000,
                        check_same_thread=False,
                    )
                )
                try:
                    _configure_store(connection, configured_ms, deadline, applied_at)
                    secure_database_files(db_path)
                    timeout_ms = _busy_timeout_ms(configured_ms, deadline)
                    connection.execute(f"PRAGMA busy_timeout={timeout_ms}")
                except BaseException:
                    # Keep failed bootstrap cleanup inside the lock already held.
                    connection.close()
                    connection = None
                    with suppress(AgentPerformanceReviewError):
                        secure_database_files(db_path)
                    raise
        except AgentPerformanceReviewError:
            raise
        except sqlite3.Error as error:
            if _sqlite_lock_error(error):
                raise store_error(EnumAgentPerformanceReviewErrorCode.TIMEOUT) from None
            raise store_error() from None
        except Exception:
            raise store_error() from None

        yield connection
        completed = True
    finally:
        if connection is not None:
            try:
                _close_store(connection, db_path, configured_ms, deadline)
            except AgentPerformanceReviewError:
                # Preserve a failed migration or an exception raised by the caller.
                if completed:
                    raise
