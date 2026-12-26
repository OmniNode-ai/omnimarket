# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ledger appender over the ledger's own append command (OMN-20807).

The dead-man runs on the host that holds the ledger, so it appends through the
ledger's validated writer (the argv it is given, with the row as the last
argument) and reads the row back from the work-ledger reader (OMN-28261). A
refused append, a row that cannot be found afterwards or a read that does not
answer is a failure.
"""

from __future__ import annotations

import subprocess
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from omnimarket.handlers.ledger_rows_via_node import (
    MAX_WINDOW_HOURS,
    read_ledger_rows_range_via_node,
)
from omnimarket.handlers.node_timeouts_reader import load_node_timeouts
from omnimarket.models.liveness.model_automation_liveness_deadman import (
    ModelDeadmanEpisodeKey,
)

_STDERR_TAIL = 200
_READER = "automation-liveness-deadman"


class LedgerCommandAppender:
    def __init__(
        self,
        command: tuple[str, ...],
        *,
        timeout_seconds: float | None = None,
        rows_reader: Callable[..., tuple[str, ...]] = read_ledger_rows_range_via_node,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._rows_reader = rows_reader
        self._sleep = sleep
        self._command = command
        timeouts = load_node_timeouts("node_automation_liveness_deadman_effect")
        self._timeout = (
            timeout_seconds
            if timeout_seconds is not None
            else timeouts.get("ledger_command_timeout_seconds")
        )
        # The projection trails an accepted append by a short time.
        self._readback_wait = timeouts.get("ledger_readback_wait_seconds")
        self._readbacks = int(
            timeouts.get("ledger_readback_window_seconds") // self._readback_wait
        )

    def find_line(self, key: ModelDeadmanEpisodeKey) -> str | None:
        needle_episode = f"| episode={key.episode_id} "
        needle_phase = f"| phase={key.phase.value} "
        since = datetime.now(UTC) - timedelta(hours=MAX_WINDOW_HOURS)
        lines = self._rows_reader(_READER, since, terms=(f"episode={key.episode_id}",))
        for line in reversed(lines):
            if needle_episode in line and needle_phase in line:
                return f"ledger:{line.split(' | ', 1)[0]}"
        return None

    def append(self, key: ModelDeadmanEpisodeKey, row: str) -> str:
        try:
            proc = subprocess.run(
                [*self._command, row],
                capture_output=True,
                text=True,
                timeout=self._timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError(
                f"ledger append timed out after {self._timeout:g}s"
            ) from exc
        except OSError as exc:
            raise RuntimeError(f"ledger append could not start: {exc}") from exc
        if proc.returncode != 0:
            tail = proc.stderr.strip()[-_STDERR_TAIL:]
            raise RuntimeError(f"ledger append returned {proc.returncode}: {tail}")
        line = self.find_line(key)
        for _ in range(self._readbacks - 1):
            if line is not None:
                break
            self._sleep(self._readback_wait)
            line = self.find_line(key)
        if line is None:
            raise RuntimeError(
                "ledger append returned 0 but the row is not in the ledger"
            )
        return line


__all__ = ["LedgerCommandAppender"]
