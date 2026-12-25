# SPDX-FileCopyrightText: 2026 Andrey Zaynulin
# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Owner-only storage and coordination for the local SQLite database."""

from __future__ import annotations

import fcntl
import os
import stat
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from omnimarket.models.agent_performance_review.model_agent_performance_review_error import (
    AgentPerformanceReviewError,
    EnumAgentPerformanceReviewErrorCode,
    ModelAgentPerformanceReviewError,
)


def store_error(
    code: EnumAgentPerformanceReviewErrorCode = EnumAgentPerformanceReviewErrorCode.STORE_UNAVAILABLE,
    *field_paths: str,
) -> AgentPerformanceReviewError:
    return AgentPerformanceReviewError(
        ModelAgentPerformanceReviewError(code=code, field_paths=field_paths)
    )


def ensure_private_directory(path: Path) -> None:
    """Allow an aliased parent, but open the data directory itself without following links."""
    try:
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(path, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
        try:
            if os.fstat(fd).st_uid != os.geteuid():
                raise store_error()
            os.fchmod(fd, 0o700)
        finally:
            os.close(fd)
    except OSError:
        raise store_error() from None


def secure_file(path: Path) -> None:
    """Protect an existing SQLite file without disturbing process-owned SQLite locks."""
    try:
        before = path.lstat()
        if not stat.S_ISREG(before.st_mode) or before.st_uid != os.geteuid():
            raise store_error()
        # Closing an unrelated descriptor for this inode can release SQLite's
        # POSIX locks. Never open an active database or its sidecars to chmod it.
        if stat.S_IMODE(before.st_mode) != 0o600:
            os.chmod(path, 0o600, follow_symlinks=False)
        after = path.lstat()
        if not os.path.samestat(before, after) or stat.S_IMODE(after.st_mode) != 0o600:
            raise store_error()
    except FileNotFoundError:
        # SQLite removes transient sidecars after a checkpoint or commit.
        return
    except (OSError, NotImplementedError):
        raise store_error() from None


def secure_database_files(db_path: Path) -> None:
    for suffix in ("", "-wal", "-shm", "-journal"):
        secure_file(db_path.with_name(db_path.name + suffix))


def prepare_database(db_path: Path) -> None:
    """Validate all existing files before SQLite runs, creating a new database at 0600."""
    secure_database_files(db_path)
    try:
        fd = os.open(db_path, os.O_CREAT | os.O_EXCL | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            os.fchmod(fd, 0o600)
        finally:
            os.close(fd)
    except FileExistsError:
        # The existing database may already be open on another connection.
        secure_file(db_path)
    except OSError:
        raise store_error() from None


@contextmanager
def initialization_lock(
    data_dir: Path, deadline: float | None, *, try_once_on_expiry: bool = False
) -> Iterator[None]:
    """Serialize connection setup and close without locking ordinary operations."""
    if not try_once_on_expiry and deadline is not None and time.monotonic() >= deadline:
        raise store_error(EnumAgentPerformanceReviewErrorCode.TIMEOUT)
    try:
        fd = os.open(
            data_dir / "init.lock",
            os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK,
            0o600,
        )
    except OSError:
        raise store_error() from None
    try:
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid():
                raise store_error()
            os.fchmod(fd, 0o600)
            if deadline is None:
                fcntl.flock(fd, fcntl.LOCK_EX)
            else:
                while try_once_on_expiry or time.monotonic() < deadline:
                    try:
                        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        break
                    except BlockingIOError:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            raise store_error(
                                EnumAgentPerformanceReviewErrorCode.TIMEOUT
                            ) from None
                        time.sleep(min(0.01, remaining))
                else:
                    raise store_error(EnumAgentPerformanceReviewErrorCode.TIMEOUT)
        except OSError:
            raise store_error() from None
        yield
    finally:
        os.close(fd)
