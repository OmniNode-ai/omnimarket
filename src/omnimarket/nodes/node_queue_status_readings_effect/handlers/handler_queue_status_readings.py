# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The three queue-status readings, produced on the runtime's schedule, detached from the status tick.

On a due tick the handler reads drain-map rows in time slices through the reader node's --out file (never its stdout),
the ledger TERMINAL rows for the delegation share, and the automation-liveness projection through the projection read
node's receipt, and writes one JSON file per reading with produced_at. A read that times out or answers nothing is a
typed UNKNOWN reading, never a missing file.
"""

from __future__ import annotations

import json
import shlex
import subprocess
import tempfile
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from omnibase_infra.runtime.models.model_runtime_tick import ModelRuntimeTick

from omnimarket.handlers.overlay_store.overlay_errors import (
    SETTINGS_UNLOADABLE_ERRORS,
    NodeOverlayNotFoundError,
)
from omnimarket.handlers.schedule_gate import ScheduleGate
from omnimarket.handlers.scheduled_overlay_refusal import ScheduledOverlayRefusalLatch
from omnimarket.models.schedule_trigger.model_schedule_trigger import (
    ModelScheduleRunEvent,
)
from omnimarket.nodes.node_queue_status_readings_effect.handlers.readings import (
    compute_delegation_share,
    drain_reading_from_reader,
    parse_liveness_receipt,
    write_reading,
)
from omnimarket.nodes.node_queue_status_readings_effect.models import (
    ModelDrainMapReading,
    ModelQueueStatusReadingsOverlay,
)

NODE_NAME = "node_queue_status_readings_effect"
READER_MODULE = "omnimarket.nodes.node_work_ledger_reader_effect"
LIVENESS_NODE = "node_projection_read_effect"

Runner = Callable[[Sequence[str], float], "subprocess.CompletedProcess[str]"]


def run_command(
    argv: Sequence[str], timeout: float
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        list(argv), capture_output=True, text=True, timeout=timeout, check=False
    )


class HandlerQueueStatusReadings:
    """Gate on the schedule, produce the three readings, return one run event."""

    def __init__(
        self,
        *,
        gate: ScheduleGate | None = None,
        refusals: ScheduledOverlayRefusalLatch | None = None,
        runner: Runner = run_command,
        environ: Mapping[str, str] | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._gate = gate or ScheduleGate(
            NODE_NAME, model=ModelQueueStatusReadingsOverlay, environ=environ
        )
        self._runner = runner
        self._clock = clock
        self._refusals = refusals or ScheduledOverlayRefusalLatch(NODE_NAME)

    def _event(
        self,
        request: ModelRuntimeTick,
        outcome: Literal["completed", "failed"],
        detail: str,
    ) -> ModelScheduleRunEvent:
        return self._gate.run_event(
            tick_id=str(request.tick_id),
            scheduled_for=request.now,
            fired_at=self._clock(),
            outcome=outcome,
            detail=detail,
        )

    @staticmethod
    def _command(declared: str) -> list[str]:
        return shlex.split(declared)

    def _drain(
        self, overlay: ModelQueueStatusReadingsOverlay, out_dir: Path, hours: int
    ) -> ModelDrainMapReading:
        python = self._command(overlay.reader_python)
        rows_path = out_dir / f"drain-map-{hours}h.rows.txt"
        if not python:
            return ModelDrainMapReading(
                status="UNKNOWN",
                hours=hours,
                reason="reader_python is not declared",
            )
        argv = [
            *python, "-m", READER_MODULE, "--reader", "drain-map", "--query", "rows",
            "--window-hours", str(hours), "--out", str(rows_path),
        ]  # fmt: skip
        try:
            done = self._runner(argv, overlay.reader_timeout_seconds)
        except subprocess.TimeoutExpired:
            return ModelDrainMapReading(
                status="UNKNOWN",
                hours=hours,
                reason=f"no answer in {overlay.reader_timeout_seconds}s",
            )
        except OSError as exc:
            return ModelDrainMapReading(status="UNKNOWN", hours=hours, reason=str(exc))
        return drain_reading_from_reader(done.stdout, done.stderr, rows_path, hours)

    def _delegation_rows(
        self, overlay: ModelQueueStatusReadingsOverlay, scratch: Path
    ) -> str | None:
        python = self._command(overlay.reader_python)
        if not python:
            return None
        path = scratch / "terminal.rows"
        argv = [
            *python, "-m", READER_MODULE, "--reader", "drain-map", "--query", "rows",
            "--window-hours", str(overlay.delegation_window_hours), "--kind", "TERMINAL",
            "--out", str(path),
        ]  # fmt: skip
        try:
            done = self._runner(argv, overlay.reader_timeout_seconds)
        except (subprocess.TimeoutExpired, OSError):
            return None
        if done.returncode not in (0, 1) or not path.is_file():
            return None
        return path.read_text(encoding="utf-8")

    def _liveness(
        self, overlay: ModelQueueStatusReadingsOverlay, scratch: Path
    ) -> dict[str, Any]:
        onex = self._command(overlay.onex_command)
        if not onex:
            return {
                "status": "UNKNOWN",
                "reason": "onex_command is not declared",
            }
        source = scratch / "request.json"
        source.write_text(
            json.dumps(
                {"topic": overlay.liveness_topic, "limit": overlay.liveness_limit}
            ),
            encoding="utf-8",
        )
        argv = [
            *onex,
            "node",
            LIVENESS_NODE,
            "--input",
            str(source),
            "--output",
            "receipt",
        ]
        try:
            done = self._runner(argv, overlay.liveness_timeout_seconds)
        except subprocess.TimeoutExpired:
            return {
                "status": "UNKNOWN",
                "reason": f"no answer in {overlay.liveness_timeout_seconds}s",
            }
        except OSError as exc:
            return {"status": "UNKNOWN", "reason": str(exc)}
        return parse_liveness_receipt(done.stdout).model_dump()

    def handle(self, request: ModelRuntimeTick) -> ModelScheduleRunEvent | None:
        try:
            overlay = self._gate.declaration()
            if not isinstance(overlay, ModelQueueStatusReadingsOverlay):
                raise NodeOverlayNotFoundError(
                    f"{NODE_NAME}: the overlay is not a queue-status readings overlay"
                )
        except SETTINGS_UNLOADABLE_ERRORS as exc:
            self._refusals.refuse(exc)
            return None
        self._refusals.recovered()
        now = request.now.astimezone(UTC)
        if not self._gate.due(now):
            return None
        self._gate.mark(now)
        out_dir = Path(overlay.output_dir)
        unknown: list[str] = []
        with tempfile.TemporaryDirectory(
            prefix="queue-status-readings-"
        ) as scratch_name:
            scratch = Path(scratch_name)
            out_dir.mkdir(parents=True, exist_ok=True)
            for hours in overlay.drain_window_hours:
                reading = self._drain(overlay, out_dir, hours)
                write_reading(
                    out_dir, f"drain-map-{hours}h", reading.model_dump(), self._clock()
                )
                if reading.status != "OK":
                    unknown.append(f"drain-map-{hours}h")
            terminal_rows = self._delegation_rows(overlay, scratch)
            if terminal_rows is None:
                delegation: dict[str, Any] = {
                    "status": "UNKNOWN",
                    "reason": "the ledger TERMINAL rows were not read",
                }
                unknown.append("delegation-share")
            else:
                since = self._clock() - timedelta(hours=overlay.delegation_window_hours)
                delegation = {
                    "status": "OK",
                    **compute_delegation_share(terminal_rows, since).model_dump(),
                }
            write_reading(out_dir, "delegation-share", delegation, self._clock())
            liveness = self._liveness(overlay, scratch)
            write_reading(out_dir, "liveness", liveness, self._clock())
            if liveness["status"] != "OK":
                unknown.append("liveness")
        detail = "unknown: " + ", ".join(unknown) if unknown else "all readings written"
        return self._event(request, "completed", detail)


__all__: list[str] = ["HandlerQueueStatusReadings"]
