# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Shared helpers of the lab-fill effect handlers (OMN-20668)."""

from __future__ import annotations

import re
import time
from datetime import UTC, datetime
from uuid import NAMESPACE_URL, UUID, uuid5

from ..protocols import ProtocolLabFillClock

FIELD = re.compile(r"^[A-Za-z][A-Za-z0-9_-]*=")


class SystemClock:
    """The wall clock; tests pass a fixed one."""

    def now_epoch_s(self) -> float:
        return time.time()

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)


def iso_utc(epoch_s: float) -> str:
    """``2026-10-09T01:02:03Z`` for an epoch second."""
    return datetime.fromtimestamp(int(epoch_s), UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def default_clock(clock: ProtocolLabFillClock | None) -> ProtocolLabFillClock:
    return clock if clock is not None else SystemClock()


def request_id(kind: str, run_key: str, attempt: int = 1) -> UUID:
    """The same fire's same row always has the same id."""
    return uuid5(NAMESPACE_URL, f"onex:lab-fill:{kind}:{run_key}:{attempt}")


def stamp_row(row: str, req: UUID, host: str) -> str:
    """``req=`` and ``via=bus:`` before the row's free text, or at its end when it has none."""
    parts = row.split(" | ")
    cells = [f"req={req}", f"via=bus:{host}"]
    if len(parts) > 2 and not FIELD.match(parts[-1].strip()):
        return " | ".join([*parts[:-1], *cells, parts[-1]])
    return " | ".join([*parts, *cells])
