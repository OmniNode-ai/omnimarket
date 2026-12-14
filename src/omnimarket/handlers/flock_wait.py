# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Wait for an exclusive advisory lock on an open file, up to a deadline."""

from __future__ import annotations

import fcntl
import time
from pathlib import Path
from typing import IO

_LOCK_POLL_SECONDS = 0.05


def wait_for_flock(handle: IO[str], lock_path: Path, timeout_seconds: float) -> None:
    """Take ``LOCK_EX`` on ``handle``, polling.

    Raises :class:`TimeoutError` after ``timeout_seconds`` rather than waiting on
    a stuck holder for ever."""
    deadline = time.monotonic() + timeout_seconds
    while True:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except BlockingIOError:
            if time.monotonic() >= deadline:
                raise TimeoutError(
                    f"another metering refresh held {lock_path} for "
                    f"{timeout_seconds:g}s"
                ) from None
            time.sleep(_LOCK_POLL_SECONDS)
