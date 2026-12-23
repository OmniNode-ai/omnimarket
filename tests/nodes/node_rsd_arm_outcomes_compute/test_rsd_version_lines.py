# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_rsd_arm_outcomes_compute: one line per RSD version, its verdict, and version 2 outside the January arms (OMN-28205).

``recorded_day_rsd_version_rows.txt`` holds ledger rows of 2026-12-22 with their principal, model, host and text cells
withheld. The ``rsd=`` cells were added by the ticket's last digit (0 and 5 control; 3, 4, 8, 9 version 1.1; 1, 2, 6, 7
version 2), because the runner did not write them yet on that day. The merge instants are the PR watcher's for that day.

Hand count, job minutes being CLAIM to TERMINAL:

- control: jobs of OMN-28165 (71.583 min), OMN-28020 (59.867) and OMN-21365 (32.6) = 164.05. Ready: #8452, #8392, #8457.
  Back within a day: #8452 (fix job 10.7 h later) and #8392 (25 min later). Merged: #8392, #8457 -> 82.0 min each.
- 1.1: jobs of OMN-28003 (55.367), OMN-27013 (33.25) and OMN-27013 again (44.5) = 133.117, on two tickets. Ready: #8450,
  #8444. Both came back. Merged: both -> 66.6 min each.
- 2: jobs of OMN-26962 (53.333), OMN-28111 (16.117), OMN-18296 (69.85) and OMN-27876 (13.8, blocked, no pull request)
  = 153.1. Ready: #8441, #8443, #8447. Back: #8447 (6.8 h later). Merged: all three -> 51.0 min each.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from omnimarket.nodes.node_rsd_arm_outcomes_compute.adapters.readers import (
    load_rsd_arm_outcomes_config,
)
from omnimarket.nodes.node_rsd_arm_outcomes_compute.handlers.handler_rsd_arm_outcomes import (
    HandlerRsdArmOutcomes,
)
from omnimarket.nodes.node_rsd_arm_outcomes_compute.models.model_rsd_arm_outcomes import (
    ModelPrFact,
    ModelPrSource,
    ModelRowsSource,
    ModelRsdArmOutcomesRequest,
    ModelRsdArmOutcomesResult,
)
from omnimarket.nodes.node_rsd_arm_outcomes_compute.runtime_rsd_arm_outcomes import (
    CONTRACT_PATH,
)

pytestmark = pytest.mark.unit

FIXTURE = Path(__file__).parent / "fixtures" / "recorded_day_rsd_version_rows.txt"
NOW = datetime(2026, 12, 24, 0, 0, tzinfo=UTC)
MERGES = {
    8441: "2026-12-22T02:29:37",
    8443: "2026-12-22T02:53:38",
    8444: "2026-12-22T03:01:23",
    8392: "2026-12-22T05:21:30",
    8450: "2026-12-22T06:26:02",
    8457: "2026-12-22T07:13:16",
    8447: "2026-12-22T10:35:36",
    8452: None,
}


def _facts(reds: dict[int, int] | None = None) -> list[ModelPrFact]:
    return [
        ModelPrFact(
            repository="omnimarket",
            number=number,
            tickets=("OMN-1",),
            merged_at=None if at is None else datetime.fromisoformat(at + "+00:00"),
            reds_after_handoff=(reds or {}).get(number),
        )
        for number, at in MERGES.items()
    ]


def _run(
    rows: list[str],
    facts: list[ModelPrFact] | None,
    now: datetime = NOW,
) -> ModelRsdArmOutcomesResult:
    pull_requests = (
        None
        if facts is None
        else ModelPrSource(read_at=now, basis="PR watcher", pull_requests=tuple(facts))
    )
    return HandlerRsdArmOutcomes().handle(
        ModelRsdArmOutcomesRequest(
            now=now,
            config=load_rsd_arm_outcomes_config(CONTRACT_PATH),
            rows=ModelRowsSource(
                read_at=now,
                basis="ledger rows",
                covers_from=datetime(2026, 10, 1, tzinfo=UTC),
                rows=tuple(rows),
            ),
            pull_requests=pull_requests,
        )
    )


def _day() -> list[str]:
    return FIXTURE.read_text(encoding="utf-8").splitlines()


def _line(result: ModelRsdArmOutcomesResult, start: str) -> str:
    (line,) = [line for line in result.lines if line.startswith(start)]
    return line


def test_a_recorded_day_gives_the_numbers_of_a_hand_count() -> None:
    result = _run(_day(), _facts())
    assert _line(result, "rsd=control ") == (
        "rsd=control tickets=3 jobs=3 open_jobs=0 | ready_prs=3 came_back_24h=2 share=0.6667 "
        "pending_window=0 reds_unread=3 | merged_prs=2 job_min=164.1 min_per_merged_pr=82.0 | found_done=0 found_done_job_min=0.0"
    )
    assert _line(result, "rsd=1.1 ") == (
        "rsd=1.1 tickets=2 jobs=3 open_jobs=0 | ready_prs=2 came_back_24h=2 share=1.0000 "
        "pending_window=0 reds_unread=2 | merged_prs=2 job_min=133.1 min_per_merged_pr=66.6 | found_done=0 found_done_job_min=0.0"
    )
    assert _line(result, "rsd=2 ") == (
        "rsd=2 tickets=4 jobs=4 open_jobs=0 | ready_prs=3 came_back_24h=1 share=0.3333 "
        "pending_window=0 reds_unread=3 | merged_prs=3 job_min=153.1 min_per_merged_pr=51.0 | found_done=0 found_done_job_min=0.0"
    )
    assert "verdict=none" in _line(result, "rsd versions verdict")


def test_an_unread_pull_request_source_prints_unread() -> None:
    line = _line(_run(_day(), None), "rsd=1.1 ")
    assert "merged_prs=unread" in line
    assert "min_per_merged_pr=unread" in line
    assert "came_back_24h=2" in line  # the later job is read from the ledger


def test_a_red_after_hand_off_is_a_return() -> None:
    line = _line(_run(_day(), _facts({8441: 1, 8443: 0})), "rsd=2 ")
    assert "came_back_24h=2 share=0.6667 pending_window=0 reds_unread=1" in line


def test_a_ready_pull_request_inside_its_window_is_not_counted_as_kept() -> None:
    early = datetime(2026, 12, 22, 4, 0, tzinfo=UTC)
    line = _line(_run(_day(), _facts(), now=early), "rsd=2 ")
    # at 04:00 nothing has come back and no window has closed
    assert "ready_prs=3 came_back_24h=0 share=unread pending_window=3" in line


def _claim(at: datetime, lane: str, ticket: int, version: str) -> str:
    return f"{at:%Y-%m-%dT%H:%M:%SZ} | CLAIM | lane={lane} | ticket=OMN-{ticket} | rsd={version} | work"


def _done(at: datetime, lane: str, ticket: int, number: int) -> str:
    return (
        f"{at:%Y-%m-%dT%H:%M:%SZ} | TERMINAL | lane={lane} | ticket=OMN-{ticket} | outcome=handed-off "
        f"| pr=omnimarket#{number} | rsd-check=READY | done"
    )


def _cohort(
    version: str,
    first: int,
    ready: int,
    back: int,
    minutes: int,
    back_after: timedelta = timedelta(hours=2),
) -> tuple[list[str], list[ModelPrFact]]:
    rows: list[str] = []
    facts: list[ModelPrFact] = []
    start = datetime(2026, 12, 22, tzinfo=UTC)
    for i in range(ready):
        number = first + i
        end = start + timedelta(minutes=minutes)
        rows.append(_claim(start, f"job-{number}", number, version))
        rows.append(_done(end, f"job-{number}", number, number))
        if i < back:
            rows.append(
                f"{end + back_after:%Y-%m-%dT%H:%M:%SZ} | CLAIM | lane=fix-{number} "
                f"| ticket=OMN-19998 | pr=omnimarket#{number} | fix"
            )
        facts.append(
            ModelPrFact(
                repository="omnimarket", number=number, tickets=(), merged_at=end
            )
        )
    return rows, facts


def _verdict(
    ready: int, back_11: int, back_2: int, minutes_2: int = 20, **kw: timedelta
) -> str:
    rows_11, facts_11 = _cohort("1.1", 1000, ready, back_11, 20, **kw)
    rows_2, facts_2 = _cohort("2", 2000, ready, back_2, minutes_2, **kw)
    result = _run(rows_11 + rows_2, facts_11 + facts_2, now=NOW + timedelta(days=3))
    return _line(result, "rsd versions verdict")


def test_no_verdict_below_forty_ready_pull_requests_per_compared_version() -> None:
    assert "verdict=none" in _verdict(39, 30, 0)


def test_version_2_is_kept_only_at_twenty_points_lower() -> None:
    assert "verdict=keep-2" in _verdict(40, 20, 12)  # 50% against 30%
    assert "verdict=drop-2" in _verdict(40, 20, 13)  # 17.5 points


def test_version_2_is_dropped_when_minutes_per_merge_rise_by_more_than_a_tenth() -> (
    None
):
    assert "verdict=keep-2" in _verdict(40, 20, 0, minutes_2=22)
    assert "verdict=drop-2" in _verdict(40, 20, 0, minutes_2=23)


def test_a_return_later_than_a_day_is_not_counted() -> None:
    rows, facts = _cohort(
        "2", 3000, 2, 2, 20, back_after=timedelta(hours=24, seconds=1)
    )
    assert "came_back_24h=0" in _line(_run(rows, facts), "rsd=2 ")


def test_the_settings_are_the_contract_config() -> None:
    config = load_rsd_arm_outcomes_config(CONTRACT_PATH)
    assert config.version_min_ready_prs == 40
    assert config.version_min_share_drop_points == 20
    assert config.version_max_minutes_rise_share == 0.10
    assert config.version_return_window_hours == 24


def test_january_comparison_leaves_version_2_tickets_out() -> None:
    result = _run(_day(), _facts())
    by_arm = {report.arm.value: report for report in result.arms}
    # OMN-26962, 28111, 18296 and 27876 carry rsd=2 and are in neither arm; 28003, 27013 and the landing jobs' 19998 stay
    assert by_arm["rsd"].n_tickets == 3
    assert by_arm["control"].n_tickets == 3
    assert result.version2_excluded == 4
    assert "version 2 tickets excluded 4" in result.lines[0]


def test_january_comparison_rollout_list_holds_the_version_2_build_tickets() -> None:
    config = load_rsd_arm_outcomes_config(CONTRACT_PATH)
    assert {"OMN-28202", "OMN-28203", "OMN-28204", "OMN-28205"} <= set(
        config.rollout_tickets
    )


def _ended(at: datetime, lane: str, ticket: int, rsd_check: str) -> str:
    return (
        f"{at:%Y-%m-%dT%H:%M:%SZ} | TERMINAL | lane={lane} | ticket=OMN-{ticket} | outcome=done "
        f"| rsd-check={rsd_check} | done"
    )


def _already_met(at: datetime, lane: str, ticket: int) -> str:
    """The row the check before sending (node_lab_fill_temporal_effect) writes for a line it ends with no job."""
    return (
        f"{at:%Y-%m-%dT%H:%M:%SZ} | STATUS | lane={lane} | state=already-met | ticket=OMN-{ticket} "
        "| repo=omnimarket | head=abc | rsd-version=2 | readings=criterion=AC1 exit=0"
    )


def test_work_already_done_counts_no_change_jobs_and_their_minutes() -> None:
    start = datetime(2026, 12, 22, tzinfo=UTC)
    rows = [
        _claim(start, "found", 4001, "1.1"),
        _ended(start + timedelta(minutes=12), "found", 4001, "NO-CHANGE"),
        _claim(start, "built", 4002, "1.1"),
        _ended(start + timedelta(minutes=30), "built", 4002, "READY"),
        _claim(start, "open", 4003, "1.1"),
    ]
    result = _run(rows, [])
    assert _line(result, "rsd=1.1 ").endswith(
        "job_min=42.0 min_per_merged_pr=none-merged | found_done=1 found_done_job_min=12.0"
    )
    assert _line(result, "rsd=2 ").endswith("found_done=0 found_done_job_min=0.0")


def test_work_already_done_counts_a_line_ended_before_sending() -> None:
    at = datetime(2026, 12, 22, tzinfo=UTC)
    rows = [
        _already_met(at, "unsent", 4010),
        # the same line's row read twice counts once
        _already_met(at, "unsent", 4010),
        # a rollout ticket is in no version line
        _already_met(at, "own-build", 28205),
    ]
    line = _line(_run(rows, []), "rsd=2 ")
    assert "jobs=0 " in line
    assert line.endswith("found_done=1 found_done_job_min=0.0")
