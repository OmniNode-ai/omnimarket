# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The queue-status readings effect writes three readings per due tick, replaying recorded real outputs (OMN-26408)."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest
import yaml
from omnibase_infra.runtime.models.model_runtime_tick import ModelRuntimeTick

from omnimarket.nodes.node_queue_status_readings_effect.handlers.handler_queue_status_readings import (
    HandlerQueueStatusReadings,
)

pytestmark = pytest.mark.unit

NODE = "node_queue_status_readings_effect"
FIXTURES = Path(__file__).parent / "fixtures"
CONTRACT = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes"
    / NODE
    / "contract.yaml"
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
                list(argv), 0, f"rows=39 path={out}\n",
                (FIXTURES / "reader_stderr_recorded.txt").read_text(encoding="utf-8"),
            )  # fmt: skip
        return subprocess.CompletedProcess(
            list(argv), 1, (FIXTURES / "liveness_receipt_recorded.json").read_text(encoding="utf-8"), ""
        )  # fmt: skip

    return run


def read(tmp_path: Path, name: str) -> dict[str, object]:
    return json.loads(
        (tmp_path / "readings" / f"{name}.json").read_text(encoding="utf-8")
    )


def test_a_due_tick_writes_the_three_readings_with_produced_at(tmp_path: Path) -> None:
    handler = HandlerQueueStatusReadings(
        environ=environ(tmp_path, [1, 169]), runner=replay(), clock=lambda: T0
    )
    event = handler.handle(tick(T0))
    assert event is not None
    assert event.outcome == "completed"
    drain = read(tmp_path, "drain-map-169h")
    assert drain["status"] == "OK"
    assert drain["hours"] == 169
    assert (
        drain["rows_bytes"]
        == (FIXTURES / "terminal_rows_1h_recorded.txt").stat().st_size
    )
    assert drain["produced_at"] == "2026-12-16T00:00:00Z"
    assert (tmp_path / "readings" / "drain-map-169h.rows.txt").is_file()
    share = read(tmp_path, "delegation-share")
    assert share["status"] == "OK"
    assert share["lanes"] == 39
    assert share["produced_at"] == "2026-12-16T00:00:00Z"


def test_the_refused_projection_is_a_typed_unknown_file(tmp_path: Path) -> None:
    handler = HandlerQueueStatusReadings(
        environ=environ(tmp_path, [1]), runner=replay(), clock=lambda: T0
    )
    event = handler.handle(tick(T0))
    assert event is not None
    liveness = read(tmp_path, "liveness")
    assert liveness["status"] == "UNKNOWN"
    assert "projection_binding_unconfigured" in str(liveness["reason"])
    assert "liveness" in event.detail


def test_a_window_that_times_out_is_unknown_and_the_others_still_write(
    tmp_path: Path,
) -> None:
    handler = HandlerQueueStatusReadings(
        environ=environ(tmp_path, [1, 169]),
        runner=replay(slow_hours="169"),
        clock=lambda: T0,
    )
    event = handler.handle(tick(T0))
    assert event is not None
    slow = read(tmp_path, "drain-map-169h")
    assert slow["status"] == "UNKNOWN"
    assert "no answer in 600s" in str(slow["reason"])
    assert read(tmp_path, "drain-map-1h")["status"] == "OK"
    assert "drain-map-169h" in event.detail


def test_a_tick_inside_the_interval_writes_nothing(tmp_path: Path) -> None:
    handler = HandlerQueueStatusReadings(
        environ=environ(tmp_path, [1]), runner=replay(), clock=lambda: T0
    )
    assert handler.handle(tick(T0)) is not None
    before = sorted(p.name for p in (tmp_path / "readings").iterdir())
    assert handler.handle(tick(T0.replace(second=30))) is None
    assert sorted(p.name for p in (tmp_path / "readings").iterdir()) == before


def test_the_contract_subscribes_the_tick_and_publishes_the_run_event() -> None:
    loaded = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    assert loaded["terminal_event"] == "onex.evt.omnimarket.schedule-run.v1"
    assert loaded["event_bus"]["subscribe_topics"] == [
        "onex.intent.platform.runtime-tick.v1"
    ]
    assert (
        loaded["input_subscriptions"][0]["operation"]
        == "queue_status_readings.scheduled_run"
    )
