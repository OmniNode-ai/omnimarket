# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Tests for the pure compute node that reads queue-status readings and formats summary lines (OMN-26408)."""

from __future__ import annotations

import subprocess
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
import yaml
from omnibase_infra.runtime.models.model_runtime_tick import ModelRuntimeTick

from omnimarket.nodes.node_queue_status_lines_compute.handlers.handler_queue_status_lines import (
    HandlerQueueStatusLines,
)
from omnimarket.nodes.node_queue_status_lines_compute.models import (
    ModelQueueStatusLinesRequest,
)
from omnimarket.nodes.node_queue_status_readings_effect.handlers.handler_queue_status_readings import (
    HandlerQueueStatusReadings,
)

pytestmark = pytest.mark.unit

NODE = "node_queue_status_readings_effect"
FIXTURES = (
    Path(__file__).resolve().parents[1]
    / "node_queue_status_readings_effect"
    / "fixtures"
)
T0 = datetime(2026, 12, 16, 0, 0, tzinfo=UTC)


def tick(at: datetime) -> ModelRuntimeTick:
    return ModelRuntimeTick(
        now=at,
        tick_id=uuid4(),
        sequence_number=1,
        scheduled_at=at,
        correlation_id=uuid4(),
        scheduler_id="runtime-fixture",
        tick_interval_ms=1000,
    )


def environ(tmp_path: Path, windows: list[int]) -> dict[str, str]:
    (tmp_path / NODE).mkdir()
    (tmp_path / NODE / "overlay.yaml").write_text(
        yaml.safe_dump(
            {
                "job_id": "queue_status_readings",
                "run_interval_seconds": 300,
                "grace_seconds": 60,
                "output_dir": str(tmp_path / "readings"),
                "reader_python": "reader-python",
                "onex_command": "onex-wrapper",
                "drain_window_hours": windows,
                "delegation_window_hours": 12,
                "reader_timeout_seconds": 600,
                "liveness_timeout_seconds": 30,
                "liveness_topic": "onex.snapshot.projection.automation-liveness.v1",
                "liveness_limit": 500,
            }
        ),
        encoding="utf-8",
    )
    return {
        "ONEX_SKILL_OVERLAY_ROOTS": str(tmp_path),
    }


def replay(slow_hours: str | None = None):
    """A runner that answers with the recorded real outputs; the slow window times out."""

    def run(argv: Sequence[str], timeout: float) -> subprocess.CompletedProcess[str]:
        if "--out" in argv:
            hours = argv[argv.index("--window-hours") + 1]
            if hours == slow_hours:
                raise subprocess.TimeoutExpired(list(argv), timeout)
            out = Path(argv[argv.index("--out") + 1])
            rows = (FIXTURES / "terminal_rows_1h_recorded.txt").read_text(
                encoding="utf-8"
            )
            out.write_text(rows, encoding="utf-8")
            return subprocess.CompletedProcess(
                list(argv),
                0,
                f"rows=39 path={out}\n",
                (FIXTURES / "reader_stderr_recorded.txt").read_text(encoding="utf-8"),
            )  # fmt: skip
        return subprocess.CompletedProcess(
            list(argv),
            1,
            (FIXTURES / "liveness_receipt_recorded.json").read_text(encoding="utf-8"),
            "",
        )  # fmt: skip

    return run


def write_real_readings(tmp_path: Path, slow_hours: str | None = None) -> Path:
    """Run the real readings node at T0; its files are the only input of the compute node."""
    effect = HandlerQueueStatusReadings(
        environ=environ(tmp_path, [1, 169]),
        runner=replay(slow_hours=slow_hours),
        clock=lambda: T0,
    )
    assert effect.handle(tick(T0)) is not None
    return tmp_path / "readings"


def lines_at(readings_dir: Path, now: datetime, drain: str = "drain-map-169h"):
    def text(name: str) -> str | None:
        path = readings_dir / f"{name}.json"
        return path.read_text(encoding="utf-8") if path.is_file() else None

    return HandlerQueueStatusLines().handle(
        ModelQueueStatusLinesRequest(
            drain_map=text(drain),
            delegation_share=text("delegation-share"),
            liveness=text("liveness"),
            now=now,
            max_age_seconds=900,
        )
    )


def test_fresh_files_from_the_real_node_give_three_lines(tmp_path: Path) -> None:
    result = lines_at(write_real_readings(tmp_path), T0 + timedelta(seconds=120))
    assert len(result.lines) == 3
    assert result.lines[0].startswith("drain_map: source=node")
    assert result.lines[0].endswith("age=120s")
    assert result.lines[1].startswith("landing delegation-share:")
    assert "39" in result.lines[1]
    assert result.lines[2].startswith("liveness UNKNOWN:")
    assert "projection_binding_unconfigured" in result.lines[2]
    assert all(line.endswith("age=120s") for line in result.lines)
    drain = next(r for r in result.readings if r.name == "drain_map")
    assert drain.status == "OK"
    assert drain.age_seconds == 120


def test_old_files_are_typed_unknown_with_their_age(tmp_path: Path) -> None:
    result = lines_at(write_real_readings(tmp_path), T0 + timedelta(seconds=7200))
    assert len(result.lines) == 3
    for reading in result.readings:
        assert reading.status == "UNKNOWN"
        assert "older than" in reading.reason
        assert reading.age_seconds == 7200
    assert all("age=7200s" in line for line in result.lines)


def test_missing_and_corrupt_files_never_raise(tmp_path: Path) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    result = lines_at(empty, T0)
    assert len(result.lines) == 3
    for reading in result.readings:
        assert reading.status == "UNKNOWN"
        assert reading.age_seconds is None
        assert "missing" in reading.reason
    readings_dir = write_real_readings(tmp_path)
    (readings_dir / "drain-map-169h.json").write_text("{broken", encoding="utf-8")
    corrupt = lines_at(readings_dir, T0)
    drain = next(r for r in corrupt.readings if r.name == "drain_map")
    assert drain.status == "UNKNOWN"
    assert "unreadable" in drain.reason
    share = next(r for r in corrupt.readings if r.name == "delegation_share")
    assert share.status == "OK"


def test_a_timed_out_window_is_unknown_and_never_names_a_fallback(
    tmp_path: Path,
) -> None:
    result = lines_at(write_real_readings(tmp_path, slow_hours="169"), T0)
    assert result.lines[0].startswith("drain_map: UNKNOWN")
    assert "source=node" not in result.lines[0]
    assert "file-fallback" not in result.lines[0]
