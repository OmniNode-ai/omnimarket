# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Per-phase progress lines and bounds for the local Done gate (OMN-25856).

The Temporal closer ran the local Done gate on two one-check contracts and got no
output for 580 to 590 s (rc=124), while a 21-check gate finished in 147 s. The gate
printed no phase line, so the stuck phase could not be named, and the closer treated
rc=124 as final.

Each bound comes from the ``dod_verify_gate_limits`` store record (OMN-28340). Every phase of a local gate run (ticket read, product-clone freshness, each item)
now writes one start line and one end line with elapsed seconds to stderr as it
happens. Each phase also carries its own bound: when it is exceeded the phase is cut
(a main-thread ``SIGALRM`` interrupts the blocked call; elsewhere the overrun is
raised when the phase returns) and :class:`GatePhaseBoundExceeded` names the phase and
the elapsed time. The collector turns that into a typed, blocking result, never a
bare timeout. The overall bound is not touched and no check is dropped.
"""

from __future__ import annotations

import signal
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager

from omnimarket.handlers.operating_limits import read_limits
from omnimarket.models.model_dod_verify_state import (
    PHASE_BOUND_MARKER,
    PHASE_TICKET_READ,
)
from omnimarket.models.model_operating_limits import ModelDodVerifyGateLimits

PHASE_CLONE_FRESHNESS = "clone_freshness"
PHASE_ITEM = "item"

# The bound of each phase kind is a key of the ``dod_verify_gate_limits`` store record.
_BOUND_KEY = {
    PHASE_TICKET_READ: "ticket_read_bound_s",
    PHASE_CLONE_FRESHNESS: "clone_freshness_bound_s",
    PHASE_ITEM: "item_bound_s",
}
GATE_LIMITS_RECORD = "dod_verify_gate_limits"


def read_gate_limits() -> ModelDodVerifyGateLimits:
    """The gate's three bounds, read now; :class:`LimitsUnreadError` names what was not read."""
    return read_limits(GATE_LIMITS_RECORD, ModelDodVerifyGateLimits)


class GatePhaseBoundExceeded(BaseException):
    """A gate phase ran past its bound; carries the phase and the elapsed time.

    A ``BaseException`` so the broad ``except Exception`` fail-closed handlers on the
    way up cannot swallow the interrupt and let the stuck phase run on; the
    collector catches it by name at the phase boundary.
    """

    def __init__(self, phase: str, elapsed_s: float, bound_s: float) -> None:
        self.phase = phase
        self.elapsed_s = elapsed_s
        self.bound_s = bound_s
        super().__init__(
            f"{PHASE_BOUND_MARKER} phase={phase} elapsed={elapsed_s:.1f}s "
            f"bound={bound_s:g}s"
        )


class _Frame:
    def __init__(self, name: str, bound_s: float) -> None:
        self.name = name
        self.bound_s = bound_s
        self.start = time.monotonic()
        self.deadline = self.start + bound_s


class GatePhaseTrace:
    """Writes phase lines and enforces phase bounds when ``limits`` are given."""

    def __init__(self, limits: ModelDodVerifyGateLimits | None = None) -> None:
        self.limits = limits
        self._stack: list[_Frame] = []
        self._origin = time.monotonic()

    def _say(self, text: str) -> None:
        sys.stderr.write(
            f"[dod-gate +{time.monotonic() - self._origin:7.1f}s] {text}\n"
        )
        sys.stderr.flush()

    def _can_alarm(self) -> bool:
        return (
            hasattr(signal, "setitimer")
            and threading.current_thread() is threading.main_thread()
        )

    def _on_alarm(self, _signum: int, _frame: object) -> None:
        now = time.monotonic()
        expired = min(self._stack, key=lambda f: f.deadline)
        raise GatePhaseBoundExceeded(expired.name, now - expired.start, expired.bound_s)

    def _rearm(self) -> None:
        if not self._can_alarm():
            return
        if not self._stack:
            signal.setitimer(signal.ITIMER_REAL, 0)
            return
        remaining = min(f.deadline for f in self._stack) - time.monotonic()
        signal.setitimer(signal.ITIMER_REAL, max(remaining, 0.001))

    @contextmanager
    def phase(self, name: str, kind: str) -> Iterator[None]:
        """Run one phase: start line, bound, end line (with outcome and elapsed)."""
        if self.limits is None:
            yield
            return
        bound_s = float(getattr(self.limits, _BOUND_KEY[kind]))
        frame = _Frame(name, bound_s)
        previous = None
        if self._can_alarm() and not self._stack:
            previous = signal.signal(signal.SIGALRM, self._on_alarm)
        self._stack.append(frame)
        self._say(f"phase={name} start bound={bound_s:g}s")
        self._rearm()
        outcome = "end"
        try:
            yield
            elapsed = time.monotonic() - frame.start
            if elapsed > bound_s:
                outcome = "bound-exceeded"
                raise GatePhaseBoundExceeded(name, elapsed, bound_s)
        except GatePhaseBoundExceeded as exc:
            outcome = "bound-exceeded"
            if exc.phase != name:
                outcome = "interrupted"
            raise
        except BaseException:
            outcome = "error"
            raise
        finally:
            self._stack.pop()
            self._rearm()
            if not self._stack and previous is not None:
                signal.signal(signal.SIGALRM, previous)
            self._say(
                f"phase={name} {outcome} elapsed={time.monotonic() - frame.start:.1f}s"
            )


DISABLED_TRACE = GatePhaseTrace()

__all__: list[str] = [
    "DISABLED_TRACE",
    "GATE_LIMITS_RECORD",
    "PHASE_BOUND_MARKER",
    "PHASE_CLONE_FRESHNESS",
    "PHASE_ITEM",
    "PHASE_TICKET_READ",
    "GatePhaseBoundExceeded",
    "GatePhaseTrace",
    "read_gate_limits",
]
