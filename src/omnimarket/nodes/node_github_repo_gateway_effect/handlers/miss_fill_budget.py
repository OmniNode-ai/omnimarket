# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The gateway's declared budget of on-demand lane job-log fills per window."""

from __future__ import annotations

import fcntl
import json
import os
import tempfile
import time
from collections.abc import Callable
from pathlib import Path

#: A record of a fill or a refusal is kept at least this long.
_RETENTION_SECONDS = 86400


class MissFillBudgetSpentError(Exception):
    """The window's declared number of on-demand fills is already spent."""


class MissFillBudget:
    """Counts a lane's on-demand job-log fills against the declared per-window budget."""

    def __init__(
        self,
        root: Path,
        *,
        max_fills: int,
        window_seconds: int,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.root = root
        self.max_fills = max_fills
        self.window_seconds = window_seconds
        self.clock = clock

    def spend(self, *, repo: str, job_id: int | None, correlation_id: str) -> None:
        """Record one fill, refusing when the window's budget is spent.

        Each charged fill and each refusal is one JSON line naming who asked. Only
        charged fills inside the window count against the budget.
        """
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        now = self.clock()
        keep_seconds = max(_RETENTION_SECONDS, self.window_seconds)
        log = self.root / "miss-fills.log"
        with (self.root / "miss-fills.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            records: list[dict[str, object]] = []
            if log.exists():
                for line in log.read_text().splitlines():
                    record = _parse(line)
                    if record is not None and now - _stamp(record) < keep_seconds:
                        records.append(record)
            charged = sum(
                1
                for record in records
                if record["outcome"] == "charged"
                and now - _stamp(record) < self.window_seconds
            )
            spent = charged >= self.max_fills
            records.append(
                {
                    "stamp": now,
                    "outcome": "refused" if spent else "charged",
                    "repo": repo,
                    "job_id": job_id,
                    "correlation_id": correlation_id,
                    "max_fills": self.max_fills,
                }
            )
            fd, name = tempfile.mkstemp(dir=self.root, suffix=".tmp")
            try:
                with os.fdopen(fd, "w") as stream:
                    stream.write("".join(json.dumps(r) + "\n" for r in records))
                Path(name).replace(log)
            finally:
                Path(name).unlink(missing_ok=True)
        if spent:
            raise MissFillBudgetSpentError(
                f"lane miss-fill budget spent: {self.max_fills} fills per "
                f"{self.window_seconds} s"
            )


def _stamp(record: dict[str, object]) -> float:
    return float(str(record["stamp"]))


def _parse(line: str) -> dict[str, object] | None:
    """One log line as a record; a bare timestamp from the earlier log is a charge."""
    try:
        value = json.loads(line)
    except ValueError:
        return None
    if isinstance(value, float | int):
        return {"stamp": float(value), "outcome": "charged"}
    if (
        isinstance(value, dict)
        and isinstance(value.get("stamp"), float | int)
        and value.get("outcome") in ("charged", "refused")
    ):
        return value
    return None
