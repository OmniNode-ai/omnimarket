# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The controller-merges alarm reads the landing controller's own decisions (OMN-26950).

On 2026-12-04 the controller merged nothing from 14:22Z to 18:50Z because its loaded launchd plist
still exported a variable the template had dropped. The zero-merge watch counted every merge in the
PR watcher state, a person's included, so nothing alarmed. The alarm below reads only the
controller's own decisions.jsonl rows of kind=merge: zero outcome=merged in 60 minutes while a merge
is deferred fires and names the newest deferral; a merge in the hour is the known good.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from omnimarket.models.silent_failure_alarm import (
    ModelControllerMergesRequest,
    ModelDrainerObservation,
)
from omnimarket.nodes.node_silent_failure_alarm_compute import (
    HandlerControllerMergesAlarm,
)
from omnimarket.nodes.node_silent_failure_alarm_effect.handlers.handler_silent_failure_alarm import (
    ControllerDecisionsUnreadableError,
    HandlerSilentFailureAlarm,
)
from omnimarket.nodes.node_silent_failure_alarm_effect.models import (
    ModelSilentFailureAlarmOptions,
    ModelSilentFailureAlarmRequest,
    ModelSilentFailureAlarmResult,
)
from tests.nodes.node_silent_failure_alarm_compute.test_golden_chain_silent_failure_alarm_compute import (
    HOST_NOW,
    Watch,
    world,
)

pytestmark = pytest.mark.unit


def _stamp(at: datetime) -> str:
    return at.strftime("%Y-%m-%dT%H:%M:%SZ")


def _options(tmp_path: Path) -> ModelSilentFailureAlarmOptions:
    options = world(tmp_path).model_copy(update={"min_merges_per_hour": 1})
    assert options.watcher_state is not None
    # A person's merges keep the watcher's own count up: the throughput alarm stays quiet.
    options.watcher_state.write_text(
        json.dumps(
            {
                "last_tick": _stamp(HOST_NOW),
                "prs": {"omnimarket#1": {"facts": {"state": "OPEN", "draft": False}}},
                "merges": {
                    f"omnimarket#{900 + n}": {
                        "merged_at": _stamp(HOST_NOW - timedelta(minutes=5 + n))
                    }
                    for n in range(8)
                },
            }
        )
    )
    return options


def _decisions(
    options: ModelSilentFailureAlarmOptions,
    rows: list[tuple[int, str, str]] | list[tuple[int, str, str, str]],
) -> None:
    """(minutes before now, outcome, detail[, subject]) as kind=merge rows of the controller's decisions.jsonl."""
    body = "".join(
        json.dumps(
            {
                "ts": _stamp(HOST_NOW - timedelta(minutes=ago)),
                "kind": "merge",
                "subject": row[3] if len(row) > 3 else "omnimarket#1",
                "outcome": row[1],
                "detail": row[2],
            }
        )
        + "\n"
        for row in rows
        for ago in (row[0],)
    )
    (options.controller_state_dir / "decisions.jsonl").write_text(
        body, encoding="utf-8"
    )


def _tick(options: ModelSilentFailureAlarmOptions) -> ModelSilentFailureAlarmResult:
    watches = {
        host: Watch(
            ModelDrainerObservation(job_state="not-running", status_readable=False)
        )
        for host in options.host_aliases
    }
    return HandlerSilentFailureAlarm(options, host_watches=watches).handle(
        ModelSilentFailureAlarmRequest(now=HOST_NOW, apply=False)
    )


def test_controller_merges_alarm_zero_merges_with_deferrals_names_the_newest_deferral(
    tmp_path: Path,
) -> None:
    """Known bad: the watcher counts 8 merges, the controller's own decisions hold none."""
    options = _options(tmp_path)
    _decisions(
        options,
        [
            (50, "deferred", "older detail"),
            (5, "deferred", "goal rule unread; admission refused"),
        ],
    )
    result = _tick(options)
    assert "controller-merges" in result.alarms, result.summary
    assert "controller_merges=ZERO" in result.summary
    (row,) = [r for r in result.rows if "class=controller-merges" in r]
    assert (
        "merged or enqueued 0 in the last 60 minutes with 1 PRs held on controller-route gates"
        in row
    )
    assert "goal rule unread; admission refused" in row
    assert "older detail" not in row


def test_controller_merges_alarm_quiet_after_a_controller_merge_in_the_hour(
    tmp_path: Path,
) -> None:
    """Known good: the same deferrals, one merge by the controller 40 minutes ago."""
    options = _options(tmp_path)
    _decisions(options, [(40, "merged", ""), (5, "deferred", "waiting on ci")])
    result = _tick(options)
    assert "controller-merges" not in result.alarms
    assert "controller_merges=MERGING" in result.summary


def test_controller_merges_alarm_ignores_a_merge_older_than_the_window(
    tmp_path: Path,
) -> None:
    options = _options(tmp_path)
    _decisions(options, [(61, "merged", ""), (5, "deferred", "waiting on ci")])
    assert "controller-merges" in _tick(options).alarms


def test_controller_merges_alarm_quiet_without_deferral_or_decisions_file(
    tmp_path: Path,
) -> None:
    options = _options(tmp_path)
    _decisions(options, [(5, "skipped", "")])
    assert "controller-merges" not in _tick(options).alarms
    (options.controller_state_dir / "decisions.jsonl").unlink()
    assert "controller-merges" not in _tick(options).alarms


def test_controller_merges_alarm_unreadable_count_is_unknown_in_the_decision() -> None:
    now = HOST_NOW
    result = HandlerControllerMergesAlarm().handle(
        ModelControllerMergesRequest(now=now)
    )
    assert result.alarm
    assert result.state == "UNKNOWN"
    off = ModelControllerMergesRequest(
        now=now, merged_in_window=0, deferred_in_window=9, window_minutes=0
    )
    assert not HandlerControllerMergesAlarm().handle(off).alarm


def test_controller_merges_alarm_reports_the_controller_merge_and_not_a_persons(
    tmp_path: Path,
) -> None:
    """AC1: the watcher state holds 8 merges by people; only a decisions.jsonl row counts."""
    options = _options(tmp_path)
    _decisions(options, [])
    persons_only = _tick(options)
    assert "controller_merged=0 " in persons_only.summary, persons_only.summary
    _decisions(options, [(5, "merged", "")])
    controller_made = _tick(options)
    assert "controller_merged=1 " in controller_made.summary, controller_made.summary


def test_controller_merges_alarm_unreadable_decisions_raise_a_typed_error(
    tmp_path: Path,
) -> None:
    """AC2: a decisions source that cannot be read is an error, never zero merges."""
    options = _options(tmp_path)
    (options.controller_state_dir / "decisions.jsonl").mkdir()
    with pytest.raises(ControllerDecisionsUnreadableError):
        _tick(options)


def test_controller_merges_alarm_queue_only_hour_with_pr_route_holds_is_quiet(
    tmp_path: Path,
) -> None:
    """The 2026-12-16 shape: queue repos get outcome=enqueued, PR-route gates hold other PRs for ticks."""
    options = _options(tmp_path)
    rows: list[tuple[int, str, str, str]] = [
        (30, "enqueued", "", "omnibase_core#7"),
        (20, "enqueued", "", "omnibase_core#8"),
    ]
    for pr in range(4):
        for tick in range(8):
            gate = "needs-proof: no lab line" if pr < 2 else "CRITERIA_DRIFT: ac moved"
            rows.append((tick * 5 + 1, "deferred", gate, f"omnimarket#{100 + pr}"))
    _decisions(options, rows)
    result = _tick(options)
    assert "controller-merges" not in result.alarms, result.summary
    assert "controller_merges=MERGING" in result.summary
    assert "controller_enqueued=2 " in result.summary


def test_controller_merges_alarm_pr_route_holds_alone_do_not_alarm(
    tmp_path: Path,
) -> None:
    """Zero acted with only PR-route holds is the controller rightly holding, not a stall."""
    options = _options(tmp_path)
    _decisions(
        options,
        [
            (5, "deferred", "needs-proof: no lab line", "omnimarket#5"),
            (4, "deferred", "CRITERIA_DRIFT: ac moved", "omnimarket#6"),
        ],
    )
    assert "controller-merges" not in _tick(options).alarms


def test_controller_merges_alarm_criteria_check_not_run_incident_shape_alarms(
    tmp_path: Path,
) -> None:
    """The 2026-12-04 shape: many rows over 3 PRs, 'criteria check not run: rc=3', nothing acted."""
    options = _options(tmp_path)
    rows = [
        (tick * 2 + 1, "deferred", "criteria check not run: rc=3", f"omnimarket#{n}")
        for n in (1, 2, 3)
        for tick in range(10)
    ]
    rows.append((1, "deferred", "needs-proof: no lab line", "omnimarket#9"))
    _decisions(options, rows)
    result = _tick(options)
    assert "controller-merges" in result.alarms, result.summary
    (row,) = [r for r in result.rows if "class=controller-merges" in r]
    assert "merged or enqueued 0 in the last 60 minutes" in row
    assert "3 PRs held on controller-route gates" in row
    assert "criteria check not run x3" in row
    assert "needs-proof" not in row


def _subject_rows(
    options: ModelSilentFailureAlarmOptions, rows: list[dict[str, object]]
) -> None:
    """Rows of the controller's decisions.jsonl: ago (minutes), subject, outcome, plus any extra keys."""
    body = "".join(
        json.dumps(
            {
                "ts": _stamp(HOST_NOW - timedelta(minutes=int(str(row["ago"])))),
                "kind": "merge",
                "detail": "held",
                **{k: v for k, v in row.items() if k != "ago"},
            }
        )
        + "\n"
        for row in rows
    )
    (options.controller_state_dir / "decisions.jsonl").write_text(
        body, encoding="utf-8"
    )


def test_controller_merges_distinct_subjects(tmp_path: Path) -> None:
    """AC1: 12 deferred rows for 3 subjects are 3 deferrals, not 12."""
    options = _options(tmp_path)
    _subject_rows(
        options,
        [
            {"ago": 50 - n, "subject": f"omnimarket#{n % 3}", "outcome": "deferred"}
            for n in range(12)
        ],
    )
    result = _tick(options)
    assert "controller-merges" in result.alarms, result.summary
    (row,) = [r for r in result.rows if "class=controller-merges" in r]
    assert "3 PRs held on controller-route gates" in row, row


def test_controller_merges_own_gate_not_counted(tmp_path: Path) -> None:
    """AC2: a subject held on its own gate is no deferral; a window of only those raises no alarm."""
    options = _options(tmp_path)
    _subject_rows(
        options,
        [
            {
                "ago": 9,
                "subject": "omnimarket#1",
                "outcome": "deferred",
                "needs_proof": True,
            },
            {
                "ago": 8,
                "subject": "omnimarket#2",
                "outcome": "deferred",
                "pipeline": True,
            },
            {
                "ago": 5,
                "subject": "omnimarket#1",
                "outcome": "deferred",
                "needs_proof": True,
            },
        ],
    )
    result = _tick(options)
    assert "controller-merges" not in result.alarms, result.summary
    # Positive control: the same subject deferred without its own gate does alarm.
    _subject_rows(
        options, [{"ago": 5, "subject": "omnimarket#1", "outcome": "deferred"}]
    )
    assert "controller-merges" in _tick(options).alarms


def test_controller_merges_distinct_merged(tmp_path: Path) -> None:
    """AC3: merged counts distinct subjects, and a subject merged and deferred counts merged only."""
    options = _options(tmp_path)
    _subject_rows(
        options,
        [
            {"ago": 30, "subject": "omnimarket#1", "outcome": "merged"},
            {"ago": 20, "subject": "omnimarket#1", "outcome": "merged"},
            {"ago": 25, "subject": "omnimarket#2", "outcome": "deferred"},
            {"ago": 10, "subject": "omnimarket#2", "outcome": "merged"},
            {"ago": 5, "subject": "omnimarket#2", "outcome": "deferred"},
        ],
    )
    result = _tick(options)
    assert "controller_merged=2 " in result.summary, result.summary
    assert "controller-merges" not in result.alarms
