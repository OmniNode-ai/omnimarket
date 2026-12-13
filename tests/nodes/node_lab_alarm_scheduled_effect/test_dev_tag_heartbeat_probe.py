# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The deploy agent unit alarm runs on the runtime tick through its own schedule job (OMN-27386)."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest
import yaml
from omnibase_core.models.dispatch.model_handler_output import ModelHandlerOutput

from omnimarket.handlers.lab_alarm_scheduled_tick import ModelLabAlarmTickOutcome
from omnimarket.nodes.node_lab_alarm_scheduled_effect.handlers.handler_lab_alarm_scheduled import (
    HandlerLabAlarmScheduled,
)
from omnimarket.nodes.node_lab_alarm_scheduled_effect.models import (
    ModelLabAlarmScheduleOverlay,
)
from tests.nodes.node_lab_alarm_scheduled_effect.test_golden_chain_lab_alarm_scheduled import (
    ALARM_NODE,
    DONE,
    NODE,
    T0,
    _RecordingTick,
    environ,
    tick,
)

pytestmark = pytest.mark.unit

JOB = "lab_alarm_dev_tag_heartbeat"


def _with_heartbeat_job(tmp_path: Path) -> dict[str, str]:
    env = environ(tmp_path)
    path = tmp_path / NODE / "overlay.yaml"
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    raw["dev_tag_heartbeat_probe"] = {
        "job_id": JOB,
        "run_interval_seconds": 600,
        "grace_seconds": 60,
    }
    path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    return env


def test_the_overlay_declares_the_heartbeat_job() -> None:
    overlay = ModelLabAlarmScheduleOverlay.model_validate(
        {
            "job_id": "lab_alarm",
            "run_interval_seconds": 300,
            "grace_seconds": 60,
            "alarm_overlay_id": ALARM_NODE,
            "dev_tag_heartbeat_probe": {
                "job_id": JOB,
                "run_interval_seconds": 600,
                "grace_seconds": 60,
            },
        }
    )
    assert overlay.dev_tag_heartbeat_probe is not None
    assert overlay.dev_tag_heartbeat_probe.job_id == JOB


def test_the_heartbeat_job_needs_a_distinct_id() -> None:
    with pytest.raises(ValueError, match="distinct job ids"):
        ModelLabAlarmScheduleOverlay.model_validate(
            {
                "job_id": "lab_alarm",
                "run_interval_seconds": 300,
                "grace_seconds": 60,
                "alarm_overlay_id": ALARM_NODE,
                "dev_tag_heartbeat_probe": {
                    "job_id": "lab_alarm",
                    "run_interval_seconds": 600,
                    "grace_seconds": 60,
                },
            }
        )


def test_the_heartbeat_job_runs_on_its_own_interval(tmp_path: Path) -> None:
    env = _with_heartbeat_job(tmp_path)
    lag = _RecordingTick(DONE)
    heartbeat = _RecordingTick(
        ModelLabAlarmTickOutcome(False, "dev_tag_heartbeat outcome=OK")
    )
    handler = HandlerLabAlarmScheduled(environ=env, tick=lag, heartbeat_tick=heartbeat)

    first = handler.handle(tick(T0))
    assert isinstance(first, ModelHandlerOutput)
    assert [event.job_id for event in first.events] == ["lab_alarm", JOB]
    assert handler.handle(tick(T0 + timedelta(seconds=299))) is None
    after = handler.handle(tick(T0 + timedelta(seconds=600)))
    assert isinstance(after, ModelHandlerOutput)
    assert [event.job_id for event in after.events] == ["lab_alarm", JOB]
    assert heartbeat.calls == [ALARM_NODE, ALARM_NODE]


def test_without_the_job_declared_the_heartbeat_never_runs(tmp_path: Path) -> None:
    env = environ(tmp_path)
    heartbeat = _RecordingTick(ModelLabAlarmTickOutcome(False, "x"))
    handler = HandlerLabAlarmScheduled(
        environ=env, tick=_RecordingTick(DONE), heartbeat_tick=heartbeat
    )
    handler.handle(tick(T0))
    assert heartbeat.calls == []
