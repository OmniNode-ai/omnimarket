# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The one thread the ledger handler runs on (OMN-27896).

Every command the serve appends reads the database's trailing window of rows into one large string for the
judge. Run on the event loop's default executor, that read lands on whichever of its 32 workers is next, and
each worker allocates from its own glibc arena. An arena that grew to hold the window keeps its freed tail
(glibc's trim threshold follows the largest block it has freed), so each worker the work visited kept about
33 MB. Measured on the lab dev pod 2026-12-19 (container anon memory with Python's own live bytes flat at
about 140 MB, 32 worker arenas holding 32 to 41 MB free each), the serve grew 35 to 50 MB a minute and
was OOMKilled at 1Gi about every 15 minutes, ten times in a row.

The host serves strictly one command at a time and the handler holds its own append lock, so nothing is lost
by giving the handler one thread: its arena is the only one that grows, to the size of one window.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from typing import Any

APPEND_THREAD_PREFIX = "work-ledger-append"

_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix=APPEND_THREAD_PREFIX)


def on_append_thread() -> bool:
    """True when the caller already runs on the handler's thread."""
    return threading.current_thread().name.startswith(APPEND_THREAD_PREFIX)


async def run_on_append_thread[T](fn: Callable[..., T], *args: Any, **kwargs: Any) -> T:
    """Run ``fn`` on the handler's thread from the event loop and await its result."""
    return await asyncio.get_running_loop().run_in_executor(
        _executor, partial(fn, *args, **kwargs)
    )


def run_on_append_thread_blocking[T](
    fn: Callable[..., T], *args: Any, **kwargs: Any
) -> T:
    """Run ``fn`` on the handler's thread and wait for it; for a caller on another worker thread, never the event loop."""
    if on_append_thread():
        return fn(*args, **kwargs)
    return _executor.submit(partial(fn, *args, **kwargs)).result()


__all__: list[str] = [
    "APPEND_THREAD_PREFIX",
    "on_append_thread",
    "run_on_append_thread",
    "run_on_append_thread_blocking",
]
