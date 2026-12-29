# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The write limit of a lab worker: how much its own folders may hold (OMN-28167).

The guard program asks, each turn of the loop that already watches the worker's deadline and stop signals,
whether the folders have passed the limit. A measurement runs on a thread of its own, so a large tree never
delays that loop. The limit is held by measurement: a worker found past it is stopped.
"""

from __future__ import annotations

import os
import stat
import threading
import time
from collections.abc import Callable

from omnimarket.nodes.node_lane_guard_unit_effect.models.model_write_limit import (
    ModelWriteLimitRequest,
    ModelWriteLimitResult,
)


def _outermost(paths: tuple[str, ...]) -> list[str]:
    """The real paths, without any that lies under another, so nothing is counted twice."""
    roots: list[str] = []
    for path in sorted({os.path.realpath(p) for p in paths}, key=len):
        if not any(path.startswith(root.rstrip(os.sep) + os.sep) for root in roots):
            roots.append(path)
    return roots


class HandlerWriteLimit:
    """Measure what a worker's folders hold and say when that passes its limit."""

    def handle(self, request: ModelWriteLimitRequest) -> ModelWriteLimitResult:
        """The bytes the paths hold on disk; the count stops as soon as it has passed the limit.

        A file with several names is counted once, a link is not followed, and a name that goes away while it
        is read counts nothing.
        """
        used = 0
        linked: set[tuple[int, int]] = set()
        folders = _outermost(request.paths)
        while folders and used <= request.limit_bytes:
            try:
                with os.scandir(folders.pop()) as entries:
                    for entry in entries:
                        try:
                            found = entry.stat(follow_symlinks=False)
                        except OSError:
                            continue
                        if stat.S_ISDIR(found.st_mode):
                            folders.append(entry.path)
                        elif found.st_nlink > 1:
                            key = (found.st_dev, found.st_ino)
                            if key in linked:
                                continue
                            linked.add(key)
                        # st_blocks counts units of 512 bytes on every file system (stat(2))
                        used += found.st_blocks * 512
            except OSError:
                continue
        return ModelWriteLimitResult(used_bytes=used, over=used > request.limit_bytes)

    def watch(
        self,
        request: ModelWriteLimitRequest,
        clock: Callable[[], float] = time.monotonic,
    ) -> Callable[[], dict[str, int]]:
        """The question the guard's loop asks: empty until a measurement has passed the limit, then the limit
        and the bytes it saw. It never blocks; a measurement starts when the last one is an interval old."""
        passed: dict[str, int] = {}
        running: list[threading.Thread] = []
        due = [clock() + request.interval_s]

        def measure() -> None:
            result = self.handle(request)
            if result.over:
                passed.update(
                    write_limit_bytes=request.limit_bytes,
                    written_bytes=result.used_bytes,
                )

        def ask() -> dict[str, int]:
            idle = not running or not running[-1].is_alive()
            if not passed and idle and clock() >= due[0]:
                due[0] = clock() + request.interval_s
                running[:] = [threading.Thread(target=measure, daemon=True)]
                running[0].start()
            return dict(passed)

        return ask


def watch(declared: str) -> Callable[[], dict[str, int]]:
    """What the guard program calls with the request its launcher put in its environment, as JSON."""
    return HandlerWriteLimit().watch(
        ModelWriteLimitRequest.model_validate_json(declared)
    )
