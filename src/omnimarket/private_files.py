# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Folders and files onex keeps for one person: this user only (OMN-26620 A23 fixer f10, item 5).

~/.omninode holds keys, model tests and delegation records. A folder created here is 0700
and a file 0600, whatever the umask. One an older onex left open to others is tightened,
when this user owns it. The same pattern as omnibase_infra's ``_make_private_dirs`` and
``_touch_private`` for the run folders.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import IO

#: The folder whose contents are tightened when found open.
_PRIVATE_ROOT = ".omninode"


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


__all__: list[str] = ["make_private_dirs", "private_append", "private_write_text"]
