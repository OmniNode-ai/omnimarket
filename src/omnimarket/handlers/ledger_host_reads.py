# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Whether the ledger guards may read the judging host's disk (OMN-25629, L11).

Two guards judge a row by a fact on the host that appends it, not by the ledger: a TERMINAL that says
``worktree=removed:<path>`` is refused while the path exists (OMN-20148), and a TERMINAL that names a delegation
receipt with no disposition is refused (OMN-20015). Both are right at append time. A replay judges a row days
later, often on another host, so the same reads answer for the replay host's disk and not for the ledger as of the
row. The replay judges inside :func:`without_host_reads`, which turns both reads off and leaves every other guard
as it is.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

_ENABLED: ContextVar[bool] = ContextVar("ledger_host_reads_enabled", default=True)
_WORKTREE_DISK: ContextVar[bool] = ContextVar("ledger_worktree_disk", default=True)


def host_reads_enabled() -> bool:
    return _ENABLED.get()


@contextmanager
def without_host_reads() -> Iterator[None]:
    token = _ENABLED.set(False)
    try:
        yield
    finally:
        _ENABLED.reset(token)


def worktree_disk_readable() -> bool:
    """Whether the judging host's disk can say anything about the row's worktree."""
    return _ENABLED.get() and _WORKTREE_DISK.get()


@contextmanager
def without_worktree_disk() -> Iterator[None]:
    """Judge a row another host wrote: its worktree is not on this disk (OMN-20275).

    Only the worktree cell stops reading the disk; every other guard, the delegation receipt one
    included, is as it was.
    """
    token = _WORKTREE_DISK.set(False)
    try:
        yield
    finally:
        _WORKTREE_DISK.reset(token)


__all__: list[str] = [
    "host_reads_enabled",
    "without_host_reads",
    "without_worktree_disk",
    "worktree_disk_readable",
]
