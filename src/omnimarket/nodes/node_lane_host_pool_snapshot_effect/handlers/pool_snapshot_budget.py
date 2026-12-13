# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The tick budget of the lane host pool snapshot step (OMN-23664): each far read answers inside the budget or is named slow.

The unit kills a pass at its run limit, and a kill writes nothing: no snapshot and no failure record, so the readers see only a stale
record (measured 2026-12-13: the open-claims read took about 60 s against a 50 s limit, 390 fill passes refused on a record that
aged out). Each read runs on a daemon thread the pass waits on only until the budget's deadline; a read that has not answered by then
is abandoned (a daemon thread never holds the process at exit) and raises ``PoolSnapshotStepSlowError`` naming the step.
"""

from __future__ import annotations

import sys
import threading
import time
from collections.abc import Callable

from omnimarket.nodes.node_lane_host_pool_snapshot_effect.handlers.snapshot_errors import (
    PoolSnapshotStepSlowError,
)


def trace(message: str) -> None:
    """One line on stderr, flushed at once: a pass the unit kills at its run limit leaves the last phase it reached in the unit's log."""
    sys.stderr.write(f"pool-snapshot: {message}\n")
    sys.stderr.flush()


class StepRead[T]:
    """One read on its own daemon thread, started at construction; ``result`` waits for it up to a deadline."""

    def __init__(
        self,
        step: str,
        read: Callable[[], T],
        *,
        budget_seconds: float,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._step = step
        self._budget = budget_seconds
        self._monotonic = monotonic
        self._started = monotonic()
        self._done = threading.Event()
        self._value: T | None = None
        self._error: BaseException | None = None
        self._read = read
        threading.Thread(
            target=self._run, name=f"pool-snapshot-{step}", daemon=True
        ).start()

    def _run(self) -> None:
        try:
            self._value = self._read()
        except BaseException as exc:  # carried to the waiting pass, which re-raises it
            self._error = exc
        finally:
            trace(
                f"step {self._step} answered after {self._monotonic() - self._started:.1f}s"
            )
            self._done.set()

    def result(self, deadline: float) -> T:
        """The read's value, its own error, or ``PoolSnapshotStepSlowError`` when it has not answered by the monotonic deadline."""
        if not self._done.wait(max(0.0, deadline - self._monotonic())):
            raise PoolSnapshotStepSlowError(
                self._step,
                elapsed_seconds=self._monotonic() - self._started,
                budget_seconds=self._budget,
            )
        if self._error is not None:
            raise self._error
        return self._value  # type: ignore[return-value]


def run_bounded(step: str, run: Callable[[], object], *, wait_seconds: float) -> bool:
    """Run ``run`` on a daemon thread and wait up to ``wait_seconds``: True when it finished, False when it was abandoned still running.

    An error it raises is raised here. The bus publishes of a pass (the record, the failed event, the emission chain) can each stall
    for the whole run limit; none may hold the pass's heartbeat and exit past it.
    """
    started = time.monotonic()
    read = StepRead(step, run, budget_seconds=wait_seconds)
    try:
        read.result(started + wait_seconds)
    except PoolSnapshotStepSlowError:
        return False
    return True


__all__: list[str] = ["StepRead", "run_bounded", "trace"]
