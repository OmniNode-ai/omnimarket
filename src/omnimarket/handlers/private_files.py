# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Folders and files onex keeps for one person: this user only (OMN-26620 A23 fixer f10, item 5).

~/.omninode holds keys, model tests and delegation records. A folder created here is 0700
and a file 0600, whatever the umask. One an older onex left open to others is tightened,
when this user owns it. The same pattern as omnibase_infra's ``_make_private_dirs`` and
``_touch_private`` for the run folders.
"""

from __future__ import annotations

import errno
import os
import stat
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import IO

#: The folder whose contents are tightened when found open.
_PRIVATE_ROOT = ".omninode"

#: What every account but the owner may do.
_OTHERS = 0o077


def _tighten(path: Path, mode: int) -> None:
    """``chmod`` ``path`` to ``mode`` when this user owns it and others can read it."""
    try:
        found = path.stat()
        if found.st_uid == os.getuid() and found.st_mode & 0o077:
            path.chmod(mode)
    except OSError:
        return


def make_private_dirs(directory: Path) -> None:
    """Create ``directory`` and its missing parents at 0700.

    Folders on the way from ``~/.omninode`` down to ``directory`` that are open to
    others are tightened. A folder outside ``~/.omninode`` that already exists is
    left as it is.
    """
    missing: list[Path] = []
    here = directory
    while not here.exists():
        missing.append(here)
        here = here.parent
    for folder in reversed(missing):
        folder.mkdir(mode=0o700, exist_ok=True)
        _tighten(folder, 0o700)
    chain = [directory, *directory.parents]
    if any(part.name == _PRIVATE_ROOT for part in chain):
        for folder in chain:
            _tighten(folder, 0o700)
            if folder.name == _PRIVATE_ROOT:
                break


@contextmanager
def private_append(path: Path) -> Iterator[IO[str]]:
    """Open ``path`` for appending, created 0600 (a lock file, say)."""
    make_private_dirs(path.parent)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    _tighten(path, 0o600)
    with os.fdopen(descriptor, "a", encoding="utf-8") as handle:
        yield handle


def private_write_text(path: Path, text: str) -> None:
    """Replace ``path`` with ``text`` in one step; the file is 0600."""
    make_private_dirs(path.parent)
    temporary = path.with_suffix(".tmp")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    _tighten(temporary, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        handle.write(text)
    temporary.replace(path)


def own_private_folder(folder: Path) -> None:
    """``folder`` at 0700, in a place where other accounts can make folders too (OMN-28240).

    In /tmp another account may have been first, or may have put a link there. Then
    ``PermissionError`` says so and nothing is stored. A folder of this user that others
    can open is closed here, before anything is written to it.
    """
    folder.parent.mkdir(parents=True, exist_ok=True)
    with suppress(FileExistsError):
        folder.mkdir(mode=0o700)
    found = folder.lstat()
    wrong = ""
    if not stat.S_ISDIR(found.st_mode):
        wrong = "nothing is stored here, it is a link or a file and not a folder"
    elif found.st_uid != os.getuid():
        wrong = "nothing is stored here, the folder belongs to another account"
    if wrong:
        raise PermissionError(errno.EPERM, wrong, str(folder))
    if found.st_mode & _OTHERS:
        folder.chmod(0o700)


def close_to_others(folder: Path) -> None:
    """Take every right of other accounts from what is in ``folder`` (OMN-28240).

    For what an older onex left. What the owner may do stays as it is. A link is not
    followed. A file that another onex takes in the same moment, or that belongs to
    another account, is passed over.
    """
    with os.scandir(folder) as entries:
        for entry in entries:
            with suppress(OSError):
                found = entry.stat(follow_symlinks=False)
                if stat.S_ISLNK(found.st_mode) or found.st_uid != os.getuid():
                    continue
                if found.st_mode & _OTHERS:
                    os.chmod(entry.path, stat.S_IMODE(found.st_mode) & ~_OTHERS)
                if stat.S_ISDIR(found.st_mode):
                    close_to_others(Path(entry.path))


def private_new(path: Path) -> IO[str]:
    """A new file to write, 0600 from its first moment (OMN-28240)."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    return os.fdopen(os.open(path, flags, 0o600), "w", encoding="utf-8")


__all__: list[str] = [
    "close_to_others",
    "make_private_dirs",
    "own_private_folder",
    "private_append",
    "private_new",
    "private_write_text",
]
