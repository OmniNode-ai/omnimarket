# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Exchange two paths in one syscall (shared by the venv installers)."""

from __future__ import annotations

import ctypes
import ctypes.util
import os
import sys
from collections.abc import Callable
from pathlib import Path

RENAME_EXCHANGE = 2  # renameat2 on Linux
RENAME_SWAP = 2  # renamex_np on macOS
AT_FDCWD = -100

Exchange = Callable[[Path, Path], None]


def exchange_paths(first: Path, second: Path) -> None:
    """Swap two paths atomically; fall back to three renames where the OS has no exchange."""
    a, b = os.fsencode(first), os.fsencode(second)
    libc = ctypes.CDLL(ctypes.util.find_library("c") or None, use_errno=True)
    if sys.platform == "darwin":
        done = libc.renamex_np(a, b, RENAME_SWAP) == 0
    elif hasattr(libc, "renameat2"):
        done = libc.renameat2(AT_FDCWD, a, AT_FDCWD, b, RENAME_EXCHANGE) == 0
    else:
        done = False
    if done:
        return
    parked = first.with_name(first.name + ".exchange-parked")
    first.rename(parked)
    try:
        second.rename(first)
    except OSError:
        parked.rename(first)
        raise
    parked.rename(second)
