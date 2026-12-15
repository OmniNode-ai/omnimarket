# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The local-file bus-read scan on the runtime's schedule (OMN-26316).

handle takes the runtime tick. A tick inside the interval returns nothing; the tick that is due scans the source tree and
judges it against the node's committed list, returning the run event (failed, naming the new readers, when the list does
not hold or is unreadable). The cadence is a default of this node's contract, not a setting read from an overlay.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from omnibase_infra.runtime.models.model_runtime_tick import ModelRuntimeTick

from omnimarket.handlers.schedule_gate import ScheduleGate
from omnimarket.models.model_local_file_bus_read_scan import (
    ModelLocalFileBusReadScanRequest,
)
from omnimarket.models.schedule_trigger.model_schedule_trigger import (
    ModelScheduleDeclaration,
    ModelScheduleRunEvent,
)
from omnimarket.nodes.node_local_file_bus_read_scan_effect.handlers.handler_local_file_bus_read_scan import (
    HandlerLocalFileBusReadScan,
    find_local_file_readers,
    read_entries,
)

NODE_NAME = "node_local_file_bus_read_scan_scheduled_effect"
_DEFAULT = ModelScheduleDeclaration(
    job_id="local_file_bus_read_scan", run_interval_seconds=86400, grace_seconds=3600
)
_PACKAGED_BASELINE = (
    Path(__file__).resolve().parents[2]
    / "node_local_file_bus_read_scan_effect"
    / "ratchet.txt"
)

# The checkout root: handlers/ -> node -> nodes -> omnimarket -> src -> root.
_DEFAULT_ROOT = Path(__file__).resolve().parents[5]


class HandlerLocalFileBusReadScanScheduled:
    """Gate on the schedule, run one scan, return the run event."""

    def __init__(
        self,
        *,
        root: Path = _DEFAULT_ROOT,
        baseline: Path = _PACKAGED_BASELINE,
        gate: ScheduleGate | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._root = root
        self._baseline = baseline
        self._gate = gate or ScheduleGate(NODE_NAME, declaration=_DEFAULT)
        self._clock = clock

    def _run(self) -> tuple[str, str]:
        try:
            listed = read_entries(self._baseline)
        except OSError as exc:
            return "failed", f"the list could not be read: {exc.__class__.__name__}"
        found = find_local_file_readers(self._root)
        verdict = HandlerLocalFileBusReadScan().handle(
            ModelLocalFileBusReadScanRequest(found=found, baseline=listed)
        )
        if verdict.ok:
            return "completed", f"entries={verdict.count} added=0 stale=0"
        return (
            "failed",
            f"entries={verdict.count} added={';'.join(verdict.added)} stale={';'.join(verdict.stale)}",
        )

    def handle(self, request: ModelRuntimeTick) -> ModelScheduleRunEvent | None:
        now = request.now.astimezone(UTC)
        if not self._gate.due(now):
            return None
        self._gate.mark(now)
        outcome, detail = self._run()
        return self._gate.run_event(
            tick_id=str(request.tick_id),
            scheduled_for=request.now,
            fired_at=self._clock(),
            outcome="completed" if outcome == "completed" else "failed",
            detail=detail,
        )


__all__: list[str] = ["HandlerLocalFileBusReadScanScheduled"]
