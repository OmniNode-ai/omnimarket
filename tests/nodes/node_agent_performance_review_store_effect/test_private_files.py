# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Exercise local review database initialization, permissions, and shutdown."""

from __future__ import annotations

import fcntl
import os
import sqlite3
import stat
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from pathlib import Path
from threading import Barrier
from unittest.mock import DEFAULT, patch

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
from omnimarket.nodes.node_agent_performance_review_store_effect.sqlite_store.private_files import (
    secure_file,
)

pytestmark = pytest.mark.unit
STAMP = "2026-04-10T09:00:00Z"
DB_NAME = "agent_performance_review.sqlite"


def _overlay(
    directory: Path, timeout_ms: int = 3000
) -> ModelAgentPerformanceReviewStoreOverlay:
    return ModelAgentPerformanceReviewStoreOverlay(
        data_dir=directory, sqlite_busy_timeout_ms=timeout_ms
    )


def test_data_directory_and_database_are_owner_only(tmp_path: Path) -> None:
    directory = tmp_path / "review"
    database = directory / DB_NAME
    with open_store(_overlay(directory), STAMP) as connection:
        assert connection.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert stat.S_IMODE(directory.stat().st_mode) == 0o700
        assert stat.S_IMODE(database.stat().st_mode) == 0o600
    assert stat.S_IMODE(database.stat().st_mode) == 0o600


def _assert_permissions(directory: Path, *, live: bool) -> None:
    assert stat.S_IMODE(directory.stat().st_mode) == 0o700
    required = {DB_NAME, "init.lock"}
    if live:
        required.update({DB_NAME + "-wal", DB_NAME + "-shm"})
    names = {child.name for child in directory.iterdir()}
    assert required <= names
    for name in (
        DB_NAME,
        "init.lock",
        DB_NAME + "-wal",
        DB_NAME + "-shm",
        DB_NAME + "-journal",
    ):
        path = directory / name
        if name in names:
            info = path.lstat()
            assert stat.S_ISREG(info.st_mode), name
            assert stat.S_IMODE(info.st_mode) == 0o600, name


def test_database_file_is_private(tmp_path: Path) -> None:
    directory = tmp_path / "existing"
    overlay = _overlay(directory)
    with open_store(overlay, STAMP) as first:
        first.execute(
            "INSERT INTO runtime_metadata(key, value) VALUES ('first', ?)",
            (b"original",),
        )
        _assert_permissions(directory, live=True)
    _assert_permissions(directory, live=False)
    with open_store(overlay, STAMP) as reopened:
        assert (
            reopened.execute(
                "SELECT value FROM runtime_metadata WHERE key='first'"
            ).fetchone()[0]
            == b"original"
        )


def test_existing_database_is_private_before_connect(tmp_path: Path) -> None:
    directory = tmp_path / "existing"
    overlay = _overlay(directory)

    def check_modes(*_args: object, **_kwargs: object) -> object:
        _assert_permissions(directory, live=True)
        return DEFAULT

    with open_store(overlay, STAMP):
        for name in (DB_NAME, DB_NAME + "-wal", DB_NAME + "-shm", "init.lock"):
            (directory / name).chmod(0o644)
        directory.chmod(0o750)
        with (
            patch.object(
                sqlite3, "connect", side_effect=check_modes, wraps=sqlite3.connect
            ) as observed,
            open_store(overlay, STAMP),
        ):
            observed.assert_called_once()
    _assert_permissions(directory, live=False)


def test_close_secures_remaining_wal_and_shared_memory(tmp_path: Path) -> None:
    directory = tmp_path / "closing"
    overlay = _overlay(directory)
    with open_store(overlay, STAMP) as first:
        first.execute("INSERT INTO runtime_metadata VALUES ('before', ?)", (b"one",))
        with open_store(overlay, STAMP) as second:
            assert (
                second.execute("SELECT count(*) FROM runtime_metadata").fetchone()[0]
                == 1
            )
            for suffix in ("-wal", "-shm"):
                (directory / (DB_NAME + suffix)).chmod(0o640)
        _assert_permissions(directory, live=True)
        first.execute("INSERT INTO runtime_metadata VALUES ('after', ?)", (b"two",))
    _assert_permissions(directory, live=False)
    with open_store(overlay, STAMP) as reopened:
        assert [
            row[0]
            for row in reopened.execute(
                "SELECT value FROM runtime_metadata ORDER BY key"
            )
        ] == [b"two", b"one"]


@pytest.mark.parametrize("fail_operation", [False, True], ids=["commit", "rollback"])
def test_contended_close_respects_call_deadline_and_releases_connection(
    tmp_path: Path, fail_operation: bool
) -> None:
    directory = tmp_path / "bounded-close"
    overlay = _overlay(directory, timeout_ms=10000)
    with open_store(overlay, STAMP):
        pass

    with (directory / "init.lock").open("rb") as holder:
        start = time.monotonic()
        outcome = (
            pytest.raises(ValueError, match="operation failed")
            if fail_operation
            else nullcontext()
        )
        with outcome, open_store(overlay, STAMP, deadline=start + 0.07) as connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                "INSERT INTO runtime_metadata VALUES ('attempt', ?)", (b"one",)
            )
            fcntl.flock(holder, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if fail_operation:
                raise ValueError("operation failed")
            connection.commit()

        # The call deadline is 0.07s and the overlay timeout ten seconds: a bound of
        # five seconds leaves a loaded runner seconds of scheduling slack (a 0.75s
        # bound failed at 0.765s on a shared runner) and still fails a close that
        # waited out the overlay timeout.
        assert time.monotonic() - start < 5.0
        with pytest.raises(sqlite3.ProgrammingError):
            connection.execute("SELECT 1")

    _assert_permissions(directory, live=False)
    with open_store(overlay, STAMP) as reopened:
        rows = reopened.execute("SELECT value FROM runtime_metadata").fetchall()
        assert [row[0] for row in rows] == ([] if fail_operation else [b"one"])


@pytest.mark.parametrize("burst", range(3))
def test_repeated_concurrent_cold_open_close_is_private_and_convergent(
    tmp_path: Path,
    burst: int,
) -> None:
    directory = tmp_path / f"cold-{burst}"
    overlay = _overlay(directory)
    start = Barrier(3)
    close = Barrier(3)

    def record(index: int) -> tuple[int, ...]:
        start.wait(timeout=10)
        with open_store(overlay, STAMP) as connection:
            versions = tuple(
                row[0]
                for row in connection.execute(
                    "SELECT version FROM schema_migrations ORDER BY version"
                )
            )
            connection.execute(
                "INSERT INTO runtime_metadata VALUES (?, ?)",
                (f"writer-{index}", b"saved"),
            )
            close.wait(timeout=10)
        return versions

    with ThreadPoolExecutor(max_workers=3) as pool:
        assert list(pool.map(record, range(3))) == [(1, 2, 3, 4, 5)] * 3
    _assert_permissions(directory, live=False)
    with open_store(overlay, STAMP) as connection:
        assert (
            connection.execute("SELECT count(*) FROM runtime_metadata").fetchone()[0]
            == 3
        )


def test_symlinked_parent_directory_remains_usable(tmp_path: Path) -> None:
    physical_parent = tmp_path / "parent"
    physical_parent.mkdir()
    parent_alias = tmp_path / "parent-alias"
    parent_alias.symlink_to(physical_parent, target_is_directory=True)
    overlay = _overlay(parent_alias / "review")
    with open_store(overlay, STAMP) as connection:
        assert (
            connection.execute("SELECT max(version) FROM schema_migrations").fetchone()[
                0
            ]
            == 5
        )
    _assert_permissions(physical_parent / "review", live=False)


def _assert_alias_refused(tmp_path: Path, filename: str | None) -> None:
    directory = tmp_path / "review"
    # Use an empty in-fixture target. No SQLite connection is made in these checks.
    target = tmp_path / "example"
    if filename is None:
        target.mkdir(mode=0o700)
        directory.symlink_to(target, target_is_directory=True)
    else:
        directory.mkdir(mode=0o700)
        target.touch(mode=0o600)
        (directory / filename).symlink_to(target)
    with patch.object(sqlite3, "connect") as connect:
        with (
            pytest.raises(AgentPerformanceReviewError) as error,
            open_store(_overlay(directory), STAMP),
        ):
            pytest.fail("Unexpected open on a non-regular store path")
        connect.assert_not_called()
    assert error.value.error.code == "store_unavailable"


def test_symlinked_database_refused_before_connect(tmp_path: Path) -> None:
    _assert_alias_refused(tmp_path, DB_NAME)


def test_symlinked_wal_refused_before_connect(tmp_path: Path) -> None:
    _assert_alias_refused(tmp_path, DB_NAME + "-wal")


@pytest.mark.parametrize(
    "filename",
    [
        pytest.param(None, id="data-directory"),
        DB_NAME + "-shm",
        DB_NAME + "-journal",
        "init.lock",
    ],
)
def test_symlinked_sensitive_paths_refused_before_open(
    tmp_path: Path, filename: str | None
) -> None:
    _assert_alias_refused(tmp_path, filename)


def test_secure_file_normalizes_existing_and_accepts_absent(tmp_path: Path) -> None:
    regular = tmp_path / "regular"
    regular.write_bytes(b"fixture only")
    regular.chmod(0o640)
    secure_file(regular)
    assert stat.S_IMODE(regular.stat().st_mode) == 0o600
    assert regular.read_bytes() == b"fixture only"
    missing = tmp_path / "absent"
    secure_file(missing)
    assert not missing.exists()


@pytest.mark.parametrize(
    "supplied_deadline", [True, False], ids=["deadline", "configured-timeout"]
)
def test_init_lock_honors_operation_deadline_and_releases_resources(
    tmp_path: Path,
    supplied_deadline: bool,
) -> None:
    directory = tmp_path / "held-lock"
    overlay = _overlay(directory, timeout_ms=3000 if supplied_deadline else 100)
    with open_store(overlay, STAMP):
        pass

    def try_open() -> None:
        deadline = time.monotonic() + 0.1 if supplied_deadline else None
        with open_store(overlay, STAMP, deadline=deadline):
            pytest.fail("Unexpected open while the initialization lock was held")

    with (
        (directory / "init.lock").open("rb") as held,
        ThreadPoolExecutor(max_workers=1) as pool,
    ):
        fcntl.flock(held, fcntl.LOCK_EX)
        attempt = pool.submit(try_open)
        try:
            with pytest.raises(AgentPerformanceReviewError) as error:
                attempt.result(timeout=1.5)
            assert error.value.error.code == "timeout"
        finally:
            fcntl.flock(held, fcntl.LOCK_UN)
    with open_store(overlay, STAMP) as reopened:
        assert (
            reopened.execute("SELECT max(version) FROM schema_migrations").fetchone()[0]
            == 5
        )


def test_expired_deadline_refuses_open(tmp_path: Path) -> None:
    with patch.object(sqlite3, "connect") as connect:
        with (
            pytest.raises(AgentPerformanceReviewError) as error,
            open_store(
                _overlay(tmp_path / "expired"), STAMP, deadline=time.monotonic() - 1
            ),
        ):
            pytest.fail("Unexpected open after an expired deadline")
        connect.assert_not_called()
    assert error.value.error.code == "timeout"


def test_secure_file_chmod_failure_fails_closed(tmp_path: Path) -> None:
    regular = tmp_path / "original"
    regular.write_bytes(b"fixture")
    regular.chmod(0o640)
    with (
        patch.object(os, "chmod", side_effect=PermissionError),
        pytest.raises(AgentPerformanceReviewError) as error,
    ):
        secure_file(regular)
    assert error.value.error.code == "store_unavailable"
    assert stat.S_IMODE(regular.stat().st_mode) == 0o640


def test_database_chmod_failure_fails_closed(tmp_path: Path) -> None:
    directory = tmp_path / "existing"
    overlay = _overlay(directory)
    with open_store(overlay, STAMP):
        pass
    database = directory / DB_NAME
    database.chmod(0o640)
    with (
        patch.object(os, "chmod", side_effect=PermissionError),
        patch.object(sqlite3, "connect") as connect,
    ):
        with (
            pytest.raises(AgentPerformanceReviewError) as error,
            open_store(overlay, STAMP),
        ):
            pytest.fail(
                "Unexpected open after failing to restrict database permissions"
            )
        connect.assert_not_called()
    assert error.value.error.code == "store_unavailable"
    with open_store(overlay, STAMP):
        assert stat.S_IMODE(database.stat().st_mode) == 0o600
