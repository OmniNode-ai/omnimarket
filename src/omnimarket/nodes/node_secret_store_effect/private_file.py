# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Replace one private file under a unit's home without following links (shared by the env-file and secret-file writers)."""

from __future__ import annotations

import os
import re
import secrets
import stat
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path

_UNIT_PATH = re.compile(r"/[A-Za-z0-9_@+=:,./~-]+")
_DIRECTORY_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_FILE_MODE = 0o600


def destination(raw: object, home: Path) -> Path:
    if not isinstance(raw, str) or not _UNIT_PATH.fullmatch(raw):
        raise ValueError("invalid unit path")
    if any(part in ("", ".", "..") for part in raw[1:].split("/")):
        raise ValueError("path must be canonical")
    path = Path(raw)
    if len(path.relative_to(home).parts) < 2:
        raise ValueError("path must be in a directory under the unit home")
    return path


@contextmanager
def _open_directory(path: Path, home: Path) -> Iterator[int]:
    """Walk without following links and pin the directory through the rename."""
    fd = os.open("/", _DIRECTORY_FLAGS)
    try:
        home_depth = len(home.parts)
        for depth, component in enumerate(path.parts[1:], start=2):
            try:
                next_fd = os.open(component, _DIRECTORY_FLAGS, dir_fd=fd)
            except FileNotFoundError:
                if depth <= home_depth:
                    raise
                with suppress(FileExistsError):
                    os.mkdir(component, 0o700, dir_fd=fd)
                next_fd = os.open(component, _DIRECTORY_FLAGS, dir_fd=fd)
            os.close(fd)
            fd = next_fd
            if depth >= home_depth:
                info = os.fstat(fd)
                if info.st_uid != os.geteuid() or info.st_mode & 0o022:
                    raise PermissionError("directory must be owned by the unit user")
        yield fd
    finally:
        os.close(fd)


def _check_existing(directory: int, name: str) -> None:
    try:
        info = os.stat(name, dir_fd=directory, follow_symlinks=False)
    except FileNotFoundError:
        return
    if (
        not stat.S_ISREG(info.st_mode)
        or stat.S_IMODE(info.st_mode) != _FILE_MODE
        or info.st_uid != os.geteuid()
        or info.st_nlink != 1
    ):
        raise PermissionError("existing env file must be a private regular file")


def replace_file(path: Path, home: Path, lines: list[bytes]) -> None:
    with _open_directory(path.parent, home) as directory:
        _check_existing(directory, path.name)
        temp = f".env-{secrets.token_hex(16)}.tmp"
        fd = os.open(
            temp,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            _FILE_MODE,
            dir_fd=directory,
        )
        try:
            with os.fdopen(fd, "wb") as stream:
                # A restrictive umask can only make the newly created file narrower.
                if stat.S_IMODE(os.fstat(stream.fileno()).st_mode) != _FILE_MODE:
                    os.fchmod(stream.fileno(), _FILE_MODE)
                stream.writelines(lines)
                stream.flush()
                os.fsync(stream.fileno())
            _check_existing(directory, path.name)
            os.replace(temp, path.name, src_dir_fd=directory, dst_dir_fd=directory)
        except BaseException:
            with suppress(FileNotFoundError):
                os.unlink(temp, dir_fd=directory)
            raise
