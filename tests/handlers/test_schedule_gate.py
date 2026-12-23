# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The schedule gate: when a scheduled job is due, and the run event it emits (OMN-19998)."""

from __future__ import annotations

import os
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from omnimarket.handlers import schedule_gate
from omnimarket.handlers.c32_scheduled_tick import ModelC32ProbeTickOutcome
from omnimarket.handlers.node_overlay_reader import (
    NodeOverlayError,
    NodeOverlayNotFoundError,
)
from omnimarket.handlers.schedule_gate import ScheduleGate
from omnimarket.models.schedule_trigger.model_schedule_trigger import (
    ModelScheduleDeclaration,
    ModelScheduleVerdictOverlay,
)
from omnimarket.nodes.node_c32_probe_scheduled_effect.handlers.handler_c32_probe_scheduled import (
    HandlerC32ProbeScheduled,
)
from tests.nodes.node_work_state_projection_scheduled_effect.support import tick

pytestmark = pytest.mark.unit
T0 = datetime(2026, 11, 8, 23, 30, tzinfo=UTC)


def _declaration(run_interval_seconds: int = 60) -> ModelScheduleDeclaration:
    return ModelScheduleDeclaration(
        job_id="job_a", run_interval_seconds=run_interval_seconds, grace_seconds=0
    )


def test_due_on_first_call() -> None:
    gate = ScheduleGate("node_a", declaration=_declaration())
    assert gate.due(T0) is True


def test_not_due_inside_the_interval() -> None:
    gate = ScheduleGate("node_a", declaration=_declaration(run_interval_seconds=60))
    gate.mark(T0)
    assert gate.due(T0 + timedelta(seconds=30)) is False


def test_due_at_exactly_the_interval() -> None:
    gate = ScheduleGate("node_a", declaration=_declaration(run_interval_seconds=60))
    gate.mark(T0)
    assert gate.due(T0 + timedelta(seconds=60)) is True


def test_a_skipped_tick_does_not_move_the_last_run() -> None:
    gate = ScheduleGate("node_a", declaration=_declaration(run_interval_seconds=60))
    gate.mark(T0)
    # A tick that is not due is skipped; mark is not called, so the last run stays.
    assert gate.due(T0 + timedelta(seconds=30)) is False
    assert gate.due(T0 + timedelta(seconds=60)) is True


def test_missing_overlay_raises_node_overlay_not_found() -> None:
    gate = ScheduleGate("node_missing", environ={})
    with pytest.raises(NodeOverlayNotFoundError):
        gate.declaration()


def test_a_zero_interval_declaration_is_refused_by_validation() -> None:
    with pytest.raises(ValidationError):
        _declaration(run_interval_seconds=0)


def test_run_event_carries_job_id_and_node_name() -> None:
    gate = ScheduleGate("node_a", declaration=_declaration())
    event = gate.run_event(
        tick_id="tick-1",
        scheduled_for=T0,
        fired_at=T0 + timedelta(seconds=1),
        outcome="completed",
    )
    assert event.job_id == "job_a"
    assert event.node_name == "node_a"


def test_loads_a_verdict_overlay(tmp_path: Path) -> None:
    overlay_dir = tmp_path / "node_x"
    overlay_dir.mkdir()
    (overlay_dir / "overlay.yaml").write_text(
        yaml.safe_dump(
            {
                "job_id": "job_x",
                "run_interval_seconds": 60,
                "grace_seconds": 0,
                "job_overlay_ids": ["node_a", "node_b"],
            }
        ),
        encoding="utf-8",
    )
    gate = ScheduleGate(
        "node_x",
        model=ModelScheduleVerdictOverlay,
        environ={"ONEX_SKILL_OVERLAY_ROOTS": str(tmp_path)},
    )
    decl = gate.declaration()
    assert isinstance(decl, ModelScheduleVerdictOverlay)
    assert decl.job_overlay_ids == ("node_a", "node_b")


def test_rejects_an_empty_job_overlay_ids() -> None:
    with pytest.raises(ValidationError):
        ModelScheduleVerdictOverlay(
            job_id="job_x",
            run_interval_seconds=60,
            grace_seconds=0,
            job_overlay_ids=(),
        )


def test_a_refused_declaration_is_not_read_again_on_the_next_tick(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A node with no declaration is ticked every second; each tick must not read the settings again (OMN-28167)."""
    reads: list[str] = []

    def refuse(overlay_id: str, *_: object) -> ModelScheduleDeclaration:
        reads.append(overlay_id)
        raise NodeOverlayNotFoundError("no record", overlay_id=overlay_id)

    monkeypatch.setattr(schedule_gate, "load_structured_overlay", refuse)
    gate = ScheduleGate("node_a")
    for _ in range(5):
        with pytest.raises(NodeOverlayNotFoundError, match="no record"):
            gate.declaration()
    assert reads == ["node_a"]


def test_a_corrected_setting_is_picked_up_at_the_end_of_the_retry_window(
    tmp_path: Path,
) -> None:
    """A declaration corrected while the process runs is read 60 s after the refused read, with no restart."""
    clock = [100.0]
    overlay = tmp_path / "node_a" / "overlay.yaml"
    overlay.parent.mkdir()
    overlay.write_text("job_id: job_a\n", encoding="utf-8")
    gate = ScheduleGate(
        "node_a",
        environ={"ONEX_SKILL_OVERLAY_ROOTS": str(tmp_path)},
        monotonic=lambda: clock[0],
    )
    with pytest.raises(NodeOverlayError, match="run_interval_seconds"):
        gate.declaration()
    overlay.write_text(yaml.safe_dump(_declaration().model_dump()), encoding="utf-8")
    clock[0] += 59.0
    with pytest.raises(NodeOverlayError, match="run_interval_seconds"):
        gate.declaration()
    clock[0] += 1.0
    assert gate.declaration() == _declaration()


def test_an_undeclared_scheduled_handler_reads_once_across_ticks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The integrated caller: a handler with no declaration still refuses every tick, and reads once (OMN-28167)."""
    reads: list[str] = []

    def refuse(overlay_id: str, *_: object) -> ModelScheduleDeclaration:
        reads.append(overlay_id)
        raise NodeOverlayNotFoundError("no record", overlay_id=overlay_id)

    monkeypatch.setattr(schedule_gate, "load_structured_overlay", refuse)
    handler = HandlerC32ProbeScheduled(environ={})
    for second in range(5):
        assert handler.handle(tick(T0 + timedelta(seconds=second))) is None
    assert reads == ["node_c32_probe_scheduled_effect"]


def test_a_corrected_setting_is_picked_up_on_the_real_clock(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A real handler, a real clock and a real overlay file: the delay from the refused read to the first run.

    The window is 2 s here. ``SCHEDULE_PICKUP_PROOF_SECONDS=60`` measures the shipped window at the runtime's
    one tick a second; run with ``-s`` to read the measured line.
    """
    window = float(os.environ.get("SCHEDULE_PICKUP_PROOF_SECONDS", "2"))
    interval = min(1.0, window / 20)
    monkeypatch.setattr(schedule_gate, "REFUSED_DECLARATION_RETRY_SECONDS", window)
    overlay = tmp_path / "node_c32_probe_scheduled_effect" / "overlay.yaml"
    overlay.parent.mkdir()
    handler = HandlerC32ProbeScheduled(
        environ={"ONEX_SKILL_OVERLAY_ROOTS": str(tmp_path)},
        tick=lambda **_: ModelC32ProbeTickOutcome(failed=False, detail="ran"),
    )
    refused_at = time.monotonic()
    assert handler.handle(tick(T0)) is None
    overlay.write_text(
        yaml.safe_dump(
            _declaration().model_dump() | {"probe_overlay_id": "node_probe"}
        ),
        encoding="utf-8",
    )
    corrected_at = time.monotonic()
    while handler.handle(tick(T0)) is None:
        assert time.monotonic() - refused_at < window + 10 * interval
        time.sleep(interval)
    ran_at = time.monotonic()
    print(
        f"window_seconds={window} tick_interval_seconds={interval} "
        f"refused_read_to_run_seconds={ran_at - refused_at:.3f} "
        f"correction_to_run_seconds={ran_at - corrected_at:.3f}"
    )
    assert window <= ran_at - refused_at < window + 2 * interval
