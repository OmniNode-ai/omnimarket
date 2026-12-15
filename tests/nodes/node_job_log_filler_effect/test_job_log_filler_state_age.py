# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27139: ModelJobLogFillerOverlay.max_state_age_seconds defaults to 3600 and explicit None disables.

The overlay must default max_state_age_seconds to 3600 when the field is absent. An explicit None disables the
age check entirely. A 12h-old state with the default bound makes fill() end FAILED and the tick exit 1 with one
alarm row.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_job_log_filler_effect import (
    runtime_job_log_filler_tick as tick,
)
from omnimarket.nodes.node_job_log_filler_effect.handlers.adapter_job_log_readers import (
    InMemoryJobLogReader,
)
from omnimarket.nodes.node_job_log_filler_effect.handlers.handler_job_log_filler import (
    HandlerJobLogFiller,
)
from omnimarket.nodes.node_job_log_filler_effect.models.model_job_log_filler import (
    EnumJobLogFillStatus,
    ModelJobLogFillRequest,
)
from tests.nodes.node_job_log_filler_effect.planted import (
    RED_JOB,
    SUMMARY_JOB,
    overlay,
    transport_for,
    watcher_state,
)

pytestmark = pytest.mark.unit
NOW = datetime(2026, 12, 15, 8, 0, tzinfo=UTC)


def _state_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, age: timedelta
) -> Path:
    state: dict[str, Any] = {
        **watcher_state(),
        "last_tick": (NOW - age).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    path = tmp_path / "pr-watcher-state.json"
    path.write_text(json.dumps(state), encoding="utf-8")
    monkeypatch.setenv("PLANTED_PR_WATCHER_STATE", str(path))
    monkeypatch.setenv("PLANTED_STATE_DIR", str(tmp_path / "rf"))
    return path


def _handler(tmp_path: Path, **settings: Any) -> HandlerJobLogFiller:
    return HandlerJobLogFiller(
        overlay=overlay(**settings),
        reader_factory=lambda _p: InMemoryJobLogReader(
            tmp_path / "job-logs",
            ttl_seconds=86400,
            tail_bytes=4096,
            transport_factory=lambda: transport_for(RED_JOB, SUMMARY_JOB),
        ),
        clock=lambda: NOW.timestamp(),
    )


def _tick(tmp_path: Path, handler: HandlerJobLogFiller) -> int:
    return tick.main(
        ["--omni-home", str(tmp_path), "--state-dir", str(tmp_path / "evidence")],
        handler=handler,
        now=NOW,
    )


def test_overlay_default_max_state_age_seconds_is_3600() -> None:
    """An overlay created without max_state_age_seconds must default to 3600."""
    ov = overlay()
    assert ov.max_state_age_seconds == 3600


def test_overlay_explicit_none_disables_age_check() -> None:
    """An overlay with max_state_age_seconds=None reads the old state without failing."""
    ov = overlay(max_state_age_seconds=None)
    assert ov.max_state_age_seconds is None


def test_a_pass_over_a_state_older_than_the_bound_fails_naming_file_and_age(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _state_file(tmp_path, monkeypatch, timedelta(hours=12))
    result = _handler(tmp_path).fill(ModelJobLogFillRequest())
    assert result.status is EnumJobLogFillStatus.FAILED
    assert result.considered == 0
    assert result.error is not None
    assert str(path) in result.error
    assert "43200" in result.error


def test_the_tick_exits_1_and_writes_one_alarm_row_for_a_stale_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _state_file(tmp_path, monkeypatch, timedelta(hours=12))
    code = _tick(tmp_path, _handler(tmp_path))
    assert code == tick.EXIT_FAILED
    evidence = json.loads((tmp_path / "evidence" / tick.EVIDENCE_FILE).read_text())
    assert evidence["status"] == "failed"
    rows = (tmp_path / "evidence" / tick.ALARM_FILE).read_text().splitlines()
    assert len(rows) == 1
    row = json.loads(rows[0])
    assert row["alarm"] == "job_log_watcher_state_stale"
    assert row["state_file"] == str(path)
    assert row["age_seconds"] == 43200
    assert row["max_state_age_seconds"] == 3600


def test_control_without_the_bound_an_old_state_is_read_as_before(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _state_file(tmp_path, monkeypatch, timedelta(hours=12))
    result = _handler(tmp_path, max_state_age_seconds=None).fill(
        ModelJobLogFillRequest()
    )
    assert result.status is not EnumJobLogFillStatus.FAILED
    assert result.considered > 0


def test_control_a_fresh_state_is_filled_and_writes_no_alarm(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _state_file(tmp_path, monkeypatch, timedelta(seconds=60))
    code = _tick(tmp_path, _handler(tmp_path))
    assert code == 0
    assert not (tmp_path / "evidence" / tick.ALARM_FILE).exists()
