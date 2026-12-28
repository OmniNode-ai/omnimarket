# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A stand-in that records every read of the environment (OMN-26906, AC4).

It replaces the two read methods of the class of ``os.environ``, so ``os.getenv``, ``in``, ``.get`` and a name
imported before the patch are all covered, and it knows no list of names. It does not see a read that goes round
that class: C code calling ``getenv``, ``posix.environ`` or the private ``os.environ._data``.

It imports no test tool, so a fresh interpreter can install it before the closer is imported.
"""

from __future__ import annotations

import linecache
import os
import sys
from collections.abc import Callable
from dataclasses import dataclass
from types import FrameType
from typing import Any

# Frames of the reading machinery itself: the line that asked is further out.
_MACHINERY = ("os.py", "_collections_abc.py", "posixpath.py", "pathlib.py")


@dataclass(frozen=True)
class Read:
    """One read: the name (``*`` for the whole environment), the line that asked and its callers."""

    name: str
    stack: tuple[tuple[str, str], ...]

    @property
    def path(self) -> str:
        return self.stack[0][0]

    @property
    def line(self) -> str:
        return self.stack[0][1]


def _is_machinery(path: str) -> bool:
    # ``pathlib`` is one file up to Python 3.12 and a folder of files from 3.13.
    folder, name = os.path.split(path)
    return name in _MACHINERY or os.path.basename(folder) == "pathlib"


def _stack() -> tuple[tuple[str, str], ...]:
    frame: FrameType | None = sys._getframe(1)
    found: list[tuple[str, str]] = []
    while frame is not None:
        path = frame.f_code.co_filename
        if path.startswith("<frozen "):
            # An import is kept as a marker: it ends a module's own code.
            if "importlib" in path:
                found.append((path, ""))
        elif path != __file__ and not _is_machinery(path):
            found.append((path, linecache.getline(path, frame.f_lineno).strip()))
        frame = frame.f_back
    return tuple(found) or (("", ""),)


class EnvReads:
    """Records every read from now until ``setattr_`` undoes its two replacements."""

    def __init__(self, patcher: Any = None) -> None:
        self.seen: list[Read] = []
        copied_at: set[tuple[str, str]] = set()
        cls = type(os.environ)
        getitem, iterate = cls.__getitem__, cls.__iter__
        setattr_: Callable[[type, str, object], None] = (
            setattr if patcher is None else patcher.setattr
        )

        def recorded_getitem(environ: Any, key: str) -> str:
            stack = _stack()
            if stack[0] not in copied_at:  # a copy is one read, already recorded
                self.seen.append(Read(key, stack))
            return getitem(environ, key)

        def recorded_iter(environ: Any) -> Any:
            stack = _stack()
            copied_at.add(stack[0])
            self.seen.append(Read("*", stack))
            return iterate(environ)

        setattr_(cls, "__getitem__", recorded_getitem)
        setattr_(cls, "__iter__", recorded_iter)
