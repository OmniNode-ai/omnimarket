# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One turn at the host's copy of the settings store, so readers that ask together read the broker once (OMN-24028).

The copy is a cursor file: the newest record of each overlay and the offsets it was folded from. Readers of one host take
turns at it under a file lock. The one whose turn it is notes when it opened the log; a reader that asked before that moment
finds its answer in the copy when its own turn comes, because everything written before it asked was already in the log.
The lock is the kernel's, so a reader that is killed gives its turn up.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

# A host with no Unix locks (Windows) still loads the commands that import the store reader.
try:
    import fcntl
except ImportError:
    _UNIX_LOCKS_MISSING = True  # only a read that takes a turn needs them

_POLL_S = 0.02


class HostReadTurn:
    """The held lock, and when the read that last completed under it opened the log."""

    def __init__(self, descriptor: int | None, source: str) -> None:
        self._descriptor = descriptor
        self._source = source

    def answers(self, asked_at: float) -> bool:
        """True when a completed read of the same source opened the log at or after ``asked_at``."""
        if self._descriptor is None:
            return False
        try:
            held = json.loads(os.pread(self._descriptor, 4096, 0) or b"{}")
            opened_at = float(held["opened_at"])
        except (OSError, ValueError, KeyError, TypeError):
            return False
        # A note from the future is a clock that was set back: it proves nothing.
        return (
            held.get("source") == self._source and asked_at <= opened_at <= time.time()
        )

    def completed(self, opened_at: float) -> None:
        if self._descriptor is None:
            return
        note = json.dumps({"source": self._source, "opened_at": opened_at}).encode()
        os.ftruncate(self._descriptor, 0)
        os.pwrite(self._descriptor, note, 0)


@asynccontextmanager
async def host_read_turn(cursor_path: Path, source: str) -> AsyncIterator[HostReadTurn]:
    """Wait for this host's turn at ``cursor_path``. A host that can keep no lock file reads without one."""
    descriptor: int | None
    try:
        cursor_path.parent.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(
            cursor_path.with_name(f"{cursor_path.name}.lock"),
            os.O_RDWR | os.O_CREAT | os.O_CLOEXEC,
            0o600,
        )
    except OSError:
        yield HostReadTurn(None, source)
        return
    try:
        while True:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                await asyncio.sleep(_POLL_S)
        yield HostReadTurn(descriptor, source)
    finally:
        os.close(descriptor)


__all__ = ["HostReadTurn", "host_read_turn"]
