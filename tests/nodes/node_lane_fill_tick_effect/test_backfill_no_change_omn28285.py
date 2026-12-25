# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28285: no line after two unchanged jobs on the same criteria, and none that quotes no criterion.

The compute tests run ``HandlerQueueBackfill`` on facts; the floor tests run ``main``, the CronJob's own entry, with the
ledger's job history replaced by fake TERMINAL rows.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from omnimarket.models.queue_backfill import (
    ModelQueueBackfillRequest,
    criteria_fingerprint,
)
from omnimarket.nodes.node_lane_fill_tick_effect import runtime_floor_history
from omnimarket.nodes.node_lane_fill_tick_effect.runtime_fill_tick import main
from omnimarket.nodes.node_queue_backfill_compute.handlers.handler_queue_backfill import (
    HandlerQueueBackfill,
)
from tests.nodes.node_lane_fill_tick_effect.test_floor_backfill import (
    T0,
    _issue,
    _Lab,
)

pytestmark = pytest.mark.unit

CRITERIA = ["AC1: the change does its thing -- falsifier: pytest"]
SPRINT_LANE = "q-sprint-omn-9001"


def _fact(**changes: Any) -> dict[str, Any]:
    fact: dict[str, Any] = {
        "id": "OMN-9001",
        "title": "t",
        "repo": "omnimarket",
        "fix_site": "omnimarket@dev:src/omnimarket/__init__.py",
        "criteria": CRITERIA,
    }
    fact.update(changes)
    return fact


def _job(
    minute: int,
    *,
    changed_nothing: bool = True,
    criteria: Sequence[str] = CRITERIA,
    lane: str = SPRINT_LANE,
) -> dict[str, Any]:
    return {
        "lane": lane,
        "ended_at": f"2026-12-22T01:{minute:02d}:00Z",
        "changed_nothing": changed_nothing,
        "criteria_fingerprint": criteria_fingerprint(criteria),
    }


def _derive(**request: Any) -> Any:
    return HandlerQueueBackfill().handle(
        ModelQueueBackfillRequest.model_validate(request)
    )


def test_backfill_two_unchanged_jobs_gives_no_line() -> None:
    result = _derive(sprint_tickets=[_fact(ended_jobs=[_job(1), _job(2)])])
    assert result.lines == []
    assert [(s.ticket, s.reason) for s in result.skipped] == [
        ("OMN-9001", "two-unchanged-jobs")
    ]


@pytest.mark.parametrize(
    "jobs",
    [
        [_job(1, criteria=["AC1: older words"]), _job(2)],
        [_job(1), _job(2, changed_nothing=False)],
        [_job(2)],
        [_job(1, lane="q-tracker-omn-9001"), _job(2)],
        [_job(1), _job(2), _job(3, changed_nothing=False)],
    ],
    ids=["criteria-changed", "job-changed", "one-job", "other-line-name", "newest-two"],
)
def test_backfill_two_unchanged_jobs_otherwise_derives(jobs: list[Any]) -> None:
    result = _derive(sprint_tickets=[_fact(ended_jobs=jobs)])
    assert [line.lane for line in result.lines] == [SPRINT_LANE]


def test_backfill_line_names_criteria_and_skips_a_line_with_none() -> None:
    bare = {"id": "OMN-1", "title": "bare"}
    result = _derive(
        sprint_tickets=[bare],
        readiness_reds=[
            {"criterion": "c", "environment": "dev"},
            {"criterion": "d", "environment": "dev", "ticket": {"id": "OMN-2"}},
        ],
        rulings=[{"ts": "2026-12-01T00:00:00Z", "pending_ticket": {"id": "OMN-3"}}],
        exception_classes=[{"name": "boom", "seen": 3}],
    )
    assert result.lines == []
    assert sorted((s.ticket, s.reason) for s in result.skipped) == [
        ("NONE", "no-criteria"),
        ("NONE", "no-criteria"),
        ("OMN-1", "no-criteria"),
        ("OMN-2", "no-criteria"),
        ("OMN-3", "no-criteria"),
    ]


def test_backfill_line_names_criteria_in_every_line_it_writes() -> None:
    result = _derive(
        sprint_tickets=[_fact(fix_site="")],
        readiness_reds=[
            {
                "criterion": "c",
                "environment": "dev",
                "ticket": _fact(id="OMN-9002"),
            }
        ],
    )
    assert len(result.lines) == 2
    for line in result.lines:
        assert f"ticket-criteria: {line.ticket}" in line.brief
        assert f"> {CRITERIA[0]}" in line.brief


def _row(at: datetime, *cells: str) -> str:
    return " | ".join(
        (
            at.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "TERMINAL",
            f"lane={SPRINT_LANE}",
            "ticket=OMN-9001",
            *cells,
        )
    )


def _remote_job(at: datetime, *cells: str) -> list[str]:
    """A remote job's two rows, seconds apart."""
    return [
        _row(at, "outcome=done", *cells),
        _row(at + timedelta(seconds=4), "outcome=done"),
    ]


def _run(lab: _Lab, rows: list[str]) -> int:
    def history(since: datetime, left_s: float, /) -> Sequence[str]:
        return rows

    return main(
        [
            "--state-dir",
            str(lab.state),
            "--plans-today-dir",
            str(lab.plans),
            "--min-lanes",
            "30",
            "--max-lanes",
            "40",
        ],
        store=lab.store,
        environ=lab.environ,
        read_lanes=lab._read_lanes,
        settle_lanes=lab._settle_lanes,
        make_placer=lab._make_placer,
        now=lambda: T0,
        deliver_alarm=lab._deliver,
        read_job_history=history,
    )


def _two_jobs(*cells: str) -> list[str]:
    return [
        *_remote_job(T0 + timedelta(hours=1), *cells),
        *_remote_job(T0 + timedelta(hours=2), *cells),
    ]


def test_backfill_two_unchanged_jobs_is_fed_by_the_floor_step(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    lab = _Lab(tmp_path, [_issue(9001)])
    assert _run(lab, []) == 0
    assert lab.lanes() == [SPRINT_LANE]
    capsys.readouterr()

    assert _run(lab, _two_jobs("rsd-check=NO-CHANGE")) == 0
    out = capsys.readouterr().out
    assert "BACKFILL-SKIP ticket=OMN-9001 reason=two-unchanged-jobs" in out


@pytest.mark.parametrize(
    "rows",
    [
        _remote_job(T0 + timedelta(hours=1), "rsd-check=NO-CHANGE"),
        _two_jobs("pr=omnimarket#1", "head=abc"),
    ],
    ids=["one-remote-job-counts-once", "jobs-that-changed-something"],
)
def test_backfill_two_unchanged_jobs_floor_step_leaves_other_histories(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], rows: list[str]
) -> None:
    lab = _Lab(tmp_path, [_issue(9001)])
    assert _run(lab, []) == 0
    assert _run(lab, rows) == 0
    assert "two-unchanged-jobs" not in capsys.readouterr().out


def test_backfill_two_unchanged_jobs_floor_step_sees_a_changed_criterion(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    lab = _Lab(tmp_path, [_issue(9001)])
    assert _run(lab, []) == 0
    lab.write_snapshot(
        [
            _issue(
                9001,
                description="fix-site: omnimarket@dev:src/omnimarket/__init__.py\n\n"
                "- [ ] AC1: the change does another thing -- falsifier: pytest",
            )
        ]
    )
    assert _run(lab, _two_jobs("rsd-check=NO-CHANGE")) == 0
    assert "two-unchanged-jobs" not in capsys.readouterr().out


@pytest.mark.parametrize("seconds_a_page", [1, 100], ids=["fast", "slow"])
def test_backfill_two_unchanged_jobs_history_read_is_bounded_as_a_whole(
    monkeypatch: pytest.MonkeyPatch, seconds_a_page: int
) -> None:
    clock = [0.0]
    limits: list[int] = []

    def ask(config: Any, argv: Any, query: Any) -> dict[str, Any]:
        limits.append(config["timeout_seconds"])
        clock[0] += seconds_a_page
        more = "next" if "cursor" not in query else None
        return {"lines": [f"row-{len(limits)}"], "next_cursor": more}

    monkeypatch.setattr(runtime_floor_history, "_ask", ask)
    monkeypatch.setattr(runtime_floor_history.time, "monotonic", lambda: clock[0])
    read = runtime_floor_history.ledger_history_reader(
        {
            "lane_rows": {
                "command_env": "READ",
                "command_args": [],
                "timeout_seconds": 170,
                "row_limit": 4000,
            }
        },
        {"READ": "reader"},
    )
    if seconds_a_page == 1:
        assert read(T0, 90.0) == ["row-1", "row-2"]
        assert limits == [90, 89]
    else:
        with pytest.raises(Exception, match="no time is left"):
            read(T0, 90.0)
        assert limits == [90]
