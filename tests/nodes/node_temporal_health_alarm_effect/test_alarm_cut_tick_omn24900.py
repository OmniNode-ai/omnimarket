# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A tick cut anywhere in its alarm append still ends in a recovery row; one failed queue read raises no alarm."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from omnimarket.nodes.node_temporal_health_alarm_effect.handlers.handler_temporal_health_alarm import (
    HandlerTemporalHealthAlarm,
)
from omnimarket.nodes.node_temporal_health_alarm_effect.handlers.temporal_cli_reader import (
    read_facts,
)
from omnimarket.nodes.node_temporal_health_alarm_effect.models.model_temporal_health_alarm import (
    ModelScheduleRuns,
    ModelTemporalHealthAlarmRequest,
    ModelTemporalHealthAlarmResult,
    ModelTemporalHealthFacts,
    ModelTemporalHealthSettings,
)

NOW = datetime(2026, 11, 16, 16, 0, 0, tzinfo=UTC)
SETTINGS = ModelTemporalHealthSettings(
    row_ticket="OMN-24900", alarm_owner="orchestrator", task_queue="q1"
)
SCHEDULE = "sprint-closer-every-2h"


class Cut(BaseException):
    """The tick is ended from outside; nothing in the tick may catch it."""


class Ledger:
    """Keeps one copy of each row, as the ledger host does for one request id. ``cut`` ends the tick in the append."""

    def __init__(self, cut: str = "", error: str = "") -> None:
        self.rows: list[str] = []
        self.cut = cut
        self.error = error

    def __call__(self, row: str) -> str:
        if self.cut == "before-the-row-lands":
            raise Cut
        if self.error:
            return self.error
        if row not in self.rows:
            self.rows.append(row)
        if self.cut == "after-the-row-lands":
            raise Cut
        return ""


def _facts(
    *,
    healthy: bool,
    minute: int,
    schedule_runs: tuple[ModelScheduleRuns, ...] = (),
) -> ModelTemporalHealthFacts:
    at = NOW + timedelta(minutes=minute)
    return ModelTemporalHealthFacts(
        read_at=at,
        server_answers=True,
        worker_polling=healthy,
        newest_poll_at=at - timedelta(seconds=5) if healthy else None,
        schedule_runs=schedule_runs,
    )


def _tick(
    ledger: Ledger, state: Path, facts: ModelTemporalHealthFacts
) -> ModelTemporalHealthAlarmResult:
    handler = HandlerTemporalHealthAlarm(settings=SETTINGS, append=ledger)
    return handler.handle(
        ModelTemporalHealthAlarmRequest(facts=facts, host="h1", state_dir=state)
    )


def _assert_alarm_then_recovery(rows: list[str]) -> None:
    assert len(rows) == 2, rows
    assert "| state=alarm |" in rows[0]
    assert "| state=recovered |" in rows[1]
    episode = "| episode=2026-11-16T16:00:00Z |"
    assert episode in rows[0]
    assert episode in rows[1]


@pytest.mark.parametrize("cut", ["before-the-row-lands", "after-the-row-lands"])
def test_a_tick_cut_in_the_append_is_recovered(tmp_path: Path, cut: str) -> None:
    ledger = Ledger(cut=cut)
    with pytest.raises(Cut):
        _tick(ledger, tmp_path, _facts(healthy=False, minute=0))
    ledger.cut = ""
    result = _tick(ledger, tmp_path, _facts(healthy=True, minute=1))
    assert result.row_kind == "recovery"
    assert result.outcome == "appended"
    _assert_alarm_then_recovery(ledger.rows)
    _tick(ledger, tmp_path, _facts(healthy=True, minute=2))
    assert len(ledger.rows) == 2


@pytest.mark.parametrize("nth_write", [1, 2])
def test_a_tick_cut_while_saving_the_episode_leaves_no_row_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, nth_write: int
) -> None:
    ledger = Ledger()
    real_replace = Path.replace
    writes: list[Path] = []

    def replace(self: Path, target: Path) -> Path:
        writes.append(self)
        if len(writes) == nth_write:
            raise Cut
        return real_replace(self, target)

    with monkeypatch.context() as patched:
        patched.setattr(Path, "replace", replace)
        with pytest.raises(Cut):
            _tick(ledger, tmp_path, _facts(healthy=False, minute=0))
    _tick(ledger, tmp_path, _facts(healthy=True, minute=1))
    if nth_write == 1:
        # Cut before the episode reached the disk: no row was sent, so none is owed.
        assert ledger.rows == []
    else:
        _assert_alarm_then_recovery(ledger.rows)


def test_a_row_not_appended_is_sent_by_the_next_tick(tmp_path: Path) -> None:
    ledger = Ledger(error="bus down")
    first = _tick(ledger, tmp_path, _facts(healthy=False, minute=0))
    assert first.outcome == "unappended"
    ledger.error = ""
    second = _tick(ledger, tmp_path, _facts(healthy=False, minute=1))
    assert (second.row_kind, second.outcome) == ("alarm", "appended")
    assert ledger.rows == [first.row]


def test_a_recovery_waits_while_the_alarm_row_cannot_be_appended(
    tmp_path: Path,
) -> None:
    ledger = Ledger(error="bus down")
    _tick(ledger, tmp_path, _facts(healthy=False, minute=0))
    result = _tick(ledger, tmp_path, _facts(healthy=True, minute=1))
    assert (result.row_kind, result.outcome) == ("alarm", "unappended")
    ledger.error = ""
    _tick(ledger, tmp_path, _facts(healthy=True, minute=2))
    _assert_alarm_then_recovery(ledger.rows)


def test_an_episode_saved_by_the_former_code_is_not_sent_again(tmp_path: Path) -> None:
    (tmp_path / "episode.json").write_text(
        json.dumps({"episode": "2026-11-16T16:00:00Z", "reasons": ["server-down"]}),
        encoding="utf-8",
    )
    ledger = Ledger()
    _tick(ledger, tmp_path, _facts(healthy=True, minute=1))
    assert len(ledger.rows) == 1
    assert "| state=recovered |" in ledger.rows[0]


@pytest.mark.parametrize("cut", ["before-the-row-lands", "after-the-row-lands"])
def test_a_schedule_alarm_cut_in_the_append_is_recovered(
    tmp_path: Path, cut: str
) -> None:
    failed = ModelScheduleRuns(schedule_id=SCHEDULE, statuses=("failed", "failed"))
    done = ModelScheduleRuns(schedule_id=SCHEDULE, statuses=("completed", "failed"))
    ledger = Ledger(cut=cut)
    with pytest.raises(Cut):
        _tick(ledger, tmp_path, _facts(healthy=True, minute=0, schedule_runs=(failed,)))
    ledger.cut = ""
    _tick(ledger, tmp_path, _facts(healthy=True, minute=1, schedule_runs=(done,)))
    _assert_alarm_then_recovery(ledger.rows)


def _read(minute: int, *, queue_fails: bool) -> ModelTemporalHealthFacts:
    at = NOW + timedelta(minutes=minute)
    pollers = {"pollers": [{"lastAccessTime": at.isoformat()}]}

    def run(argv: list[str], timeout_s: float) -> tuple[int, str, str]:
        if "health" in argv:
            return 0, "SERVING", ""
        if queue_fails:
            return 1, "", "stream terminated by RST_STREAM with error code: CANCEL"
        return 0, json.dumps(pollers), ""

    return read_facts(SETTINGS, now=at, runner=run)


def test_one_failed_queue_read_writes_no_alarm_row(tmp_path: Path) -> None:
    ledger = Ledger()
    first = _tick(ledger, tmp_path, _read(0, queue_fails=True))
    assert first.row_kind == "none"
    _tick(ledger, tmp_path, _read(1, queue_fails=False))
    _tick(ledger, tmp_path, _read(2, queue_fails=True))
    assert ledger.rows == []


def test_two_failed_queue_reads_in_a_row_alarm_once(tmp_path: Path) -> None:
    ledger = Ledger()
    for minute in range(4):
        _tick(ledger, tmp_path, _read(minute, queue_fails=True))
    assert len(ledger.rows) == 1
    assert "| reasons=worker-not-polling,no-task-polled |" in ledger.rows[0]
    assert "RST_STREAM" in ledger.rows[0]
    _tick(ledger, tmp_path, _read(4, queue_fails=False))
    assert "| state=recovered |" in ledger.rows[1]


def test_a_failed_queue_read_does_not_recover_an_open_episode(tmp_path: Path) -> None:
    ledger = Ledger()
    _tick(ledger, tmp_path, _facts(healthy=False, minute=0))
    result = _tick(ledger, tmp_path, _read(1, queue_fails=True))
    assert result.verdict == "unhealthy"
    assert len(ledger.rows) == 1
