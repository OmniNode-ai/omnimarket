# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""How many events lie in the event folder, kept beside them (OMN-26620 AC215).

To hold its limits, storing one event listed the folder and measured every file in it, so
it took longer with every event that was there. The count is kept in ``counted`` with the
time at which the folder last changed. While that time is the same, nobody else has added
or taken a file, and the count is right. Otherwise the folder is counted again: an older
onex, or a person, may have changed it.

``counted`` is written in place, under a lock, so writing it does not change that time. It
is no ``.json`` file: every onex takes those for events.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import time
from collections.abc import Iterator
from dataclasses import asdict, dataclass, field
from functools import cache
from pathlib import Path
from typing import IO

import yaml

NAME = "counted"


@dataclass(frozen=True)
class _Settings:
    """event_count.yaml, which says what each is for."""

    patience_seconds: float
    look_seconds: float
    most_bytes: int


@cache
def _settings() -> _Settings:
    here = Path(__file__).with_name("event_count.yaml")
    return _Settings(**yaml.safe_load(here.read_text(encoding="utf-8")))


@dataclass
class FolderCount:
    """What lies in the folder. ``progress`` names the events that may be dropped, oldest
    first, with their sizes: their number has a limit, so the count stays small."""

    changed: int = 0
    results: int = 0
    result_bytes: int = 0
    progress: list[tuple[str, int]] = field(default_factory=list)
    folders: list[str] = field(default_factory=list)

    @property
    def progress_bytes(self) -> int:
        return sum(size for _, size in self.progress)

    def take(self, name: str, *, result: bool, size: int) -> None:
        """An event has left the folder."""
        if result:
            self.results -= 1
            self.result_bytes -= size
        else:
            self.progress = [one for one in self.progress if one[0] != name]


def changed_at(folder: Path) -> int:
    """When a file was last added to the folder or taken from it."""
    return folder.stat().st_mtime_ns


def read_count(kept: IO[bytes] | None) -> FolderCount | None:
    """The count as it was kept, or None when there is none that can be read."""
    if kept is None:
        return None
    try:
        kept.seek(0)
        read = json.loads(kept.read(_settings().most_bytes))
        return FolderCount(
            changed=int(read["changed"]),
            results=int(read["results"]),
            result_bytes=int(read["result_bytes"]),
            progress=[(str(name), int(size)) for name, size in read["progress"]],
            folders=[str(name) for name in read["folders"]],
        )
    except (
        OSError,
        ArithmeticError,
        ValueError,
        LookupError,
        TypeError,
        RecursionError,
    ):
        return None


def keep_count(kept: IO[bytes] | None, count: FolderCount) -> None:
    """Keep the count. One that was written half is counted again."""
    if kept is None:
        return
    with contextlib.suppress(OSError):
        kept.seek(0)
        kept.truncate()
        kept.write(json.dumps(asdict(count)).encode("utf-8"))


@contextlib.contextmanager
def held_count(folder: Path, *, owner_only: bool) -> Iterator[IO[bytes] | None]:
    """The file with the count, held alone. None where it cannot be had: then the folder
    is counted, and the event is stored all the same."""
    flags = os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW
    try:
        number = os.open(folder / NAME, flags, 0o600 if owner_only else 0o666)
    except OSError:
        yield None
        return
    with os.fdopen(number, "r+b", buffering=0) as kept:
        yield kept if _alone(kept) else None


def _alone(kept: IO[bytes]) -> bool:
    until = time.monotonic() + _settings().patience_seconds
    while True:
        try:
            fcntl.flock(kept, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except BlockingIOError:
            if time.monotonic() >= until:
                return False
            time.sleep(_settings().look_seconds)
        except OSError:  # a file system that knows no locks
            return False


__all__: list[str] = [
    "NAME",
    "FolderCount",
    "changed_at",
    "held_count",
    "keep_count",
    "read_count",
]
