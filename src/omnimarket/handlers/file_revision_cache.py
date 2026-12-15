# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read a file once per revision (path, mtime, size) and hand every caller its own copy (OMN-27598)."""

from __future__ import annotations

import copy
from collections.abc import Callable
from functools import lru_cache
from pathlib import Path


class ReadOncePerRevision[T]:
    """Wrap a loader of one file: an unchanged file is parsed once, an edited file is parsed again.

    A read that raises is never kept, a missing file fails closed with FileNotFoundError, and every
    caller gets a deep copy, so a caller that edits its result never changes what the next caller reads.
    """

    def __init__(
        self, load: Callable[[Path], T], default_path: Path, what: str
    ) -> None:
        self._load = load
        self._default_path = default_path
        self._what = what
        self._revision = lru_cache(maxsize=16)(self._read)
        self.__doc__ = load.__doc__

    def _read(self, path: Path, mtime_ns: int, size: int) -> T:
        del mtime_ns, size  # the revision is the cache key
        return self._load(path)

    def cache_clear(self) -> None:
        self._revision.cache_clear()

    def __call__(self, config_path: str | Path | None = None) -> T:
        path = Path(config_path) if config_path is not None else self._default_path
        if not path.is_file():
            raise FileNotFoundError(f"{self._what} not found at {path}")
        stat = path.stat()
        return copy.deepcopy(self._revision(path, stat.st_mtime_ns, stat.st_size))


class _Decorator:
    """Decorator form of :class:`ReadOncePerRevision` for a loader that defaults to ``default_path``."""

    def __init__(self, default_path: Path, what: str) -> None:
        self._default_path = default_path
        self._what = what

    def __call__[T](self, load: Callable[[Path], T]) -> ReadOncePerRevision[T]:
        return ReadOncePerRevision(load, self._default_path, self._what)


def read_once_per_revision(default_path: Path, what: str) -> _Decorator:
    """Decorator form of :class:`ReadOncePerRevision` for a loader that defaults to ``default_path``."""
    return _Decorator(default_path, what)
