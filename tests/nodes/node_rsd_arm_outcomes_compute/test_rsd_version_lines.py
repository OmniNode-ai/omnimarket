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

import io
import json
import shlex
import sys
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from omnimarket.nodes.node_rsd_arm_outcomes_compute import (
    runtime_rsd_arm_outcomes,
    runtime_rsd_arm_outcomes_tick,
)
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
        " | handover_ready=0 handover_not_ready=0 handover_cannot_check=0"
    )
    assert _line(result, "rsd=1.1 ") == (
        "rsd=1.1 tickets=2 jobs=3 open_jobs=0 | ready_prs=2 came_back_24h=2 share=1.0000 "
        "pending_window=0 reds_unread=2 | merged_prs=2 job_min=133.1 min_per_merged_pr=66.6 | found_done=0 found_done_job_min=0.0"
        " | handover_ready=0 handover_not_ready=0 handover_cannot_check=0"
    )
    assert _line(result, "rsd=2 ") == (
        "rsd=2 tickets=4 jobs=4 open_jobs=0 | ready_prs=3 came_back_24h=1 share=0.3333 "
        "pending_window=0 reds_unread=3 | merged_prs=3 job_min=153.1 min_per_merged_pr=51.0 | found_done=0 found_done_job_min=0.0"
        " | handover_ready=0 handover_not_ready=0 handover_cannot_check=0"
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
    assert (
        "job_min=42.0 min_per_merged_pr=none-merged | found_done=1 found_done_job_min=12.0 |"
        in _line(result, "rsd=1.1 ")
    )
    assert "found_done=0 found_done_job_min=0.0 |" in _line(result, "rsd=2 ")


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
    assert "found_done=1 found_done_job_min=0.0 |" in line


def _handed_over(
    at: datetime, lane: str, ticket: int, version: str, answer: str
) -> list[str]:
    return [
        _claim(at, lane, ticket, version),
        f"{at + timedelta(minutes=5):%Y-%m-%dT%H:%M:%SZ} | TERMINAL | lane={lane} | ticket=OMN-{ticket} "
        f"| outcome=done | rsd-handover={answer} | done",
    ]


def _handover_rows() -> list[str]:
    at = datetime(2026, 12, 22, tzinfo=UTC)
    answers = (
        "READY",
        "READY",
        "NOT-READY",
        "CANNOT-CHECK",
        "CANNOT-CHECK",
        "CANNOT-CHECK",
    )
    rows = [
        row
        for i, answer in enumerate(answers)
        for row in _handed_over(at, f"v2-{i}", 4101 + i, "2", answer)
    ]
    return rows + _handed_over(at, "v11", 4201, "1.1", "NOT-READY")


def test_handover_answers_are_counted_apart_on_each_version_line() -> None:
    result = _run(_handover_rows(), [])
    assert _line(result, "rsd=2 ").endswith(
        "| handover_ready=2 handover_not_ready=1 handover_cannot_check=3"
    )
    assert _line(result, "rsd=1.1 ").endswith(
        "| handover_ready=0 handover_not_ready=1 handover_cannot_check=0"
    )
    assert _line(result, "rsd=control ").endswith(
        "| handover_ready=0 handover_not_ready=0 handover_cannot_check=0"
    )


def _tick(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    environ: dict[str, str],
    loader_code: int = 0,
) -> tuple[int, str]:
    """One pass of the daily tick over ``_handover_rows``, the bus read replaced; the report and handler are the real ones."""

    def loader(argv: Sequence[str]) -> int:
        if loader_code == 0:
            print("\n".join(_handover_rows()))
        return loader_code

    load = runtime_rsd_arm_outcomes.load_rsd_arm_outcomes_config
    monkeypatch.setattr(runtime_rsd_arm_outcomes, "rows_loader_main", loader)
    monkeypatch.setattr(
        runtime_rsd_arm_outcomes,
        "load_rsd_arm_outcomes_config",
        lambda path: load(path).model_copy(update={"history_min_rows_per_day": 0}),
    )
    out = io.StringIO()
    code = runtime_rsd_arm_outcomes_tick.main(
        ["--omni-home", str(tmp_path / "omni"), "--state-dir", str(tmp_path / "state")],
        stdout=out,
        environ=environ,
    )
    return code, out.getvalue()


def _append_command(tmp_path: Path, exit_code: int = 0) -> dict[str, str]:
    """A stand-in for the bus append command: keeps what it was given and answers one receipt.

    The receipt carries the request id the command was given; exit 65 is a refusal and says so."""
    script = tmp_path / "append.py"
    receipt = {
        "status": "refused" if exit_code == 65 else "accepted",
        "exit_code": exit_code,
        "message": "a stand-in answer",
        "ledger_lines": [],
        "ledger_host": "a-ledger-host",
        "duration_ms": 1,
    }
    script.write_text(
        "import json, pathlib, sys\n"
        f"kept = pathlib.Path({str(tmp_path / 'appended.jsonl')!r})\n"
        "with kept.open('a') as held:\n"
        "    held.write(json.dumps({'argv': sys.argv[1:], 'rows': sys.stdin.read()}) + '\\n')\n"
        "asked = sys.argv[sys.argv.index('--request-id') + 1]\n"
        f"print(json.dumps({receipt!r} | {{'request_id': asked}}))\n"
        f"sys.exit({exit_code})\n",
        encoding="utf-8",
    )
    return {
        "ONEX_LEDGER_BUS_APPEND_COMMAND": shlex.join([sys.executable, str(script)]),
        "ONEX_LEDGER_HOST_NAME": "a-host",
    }


def _appended(tmp_path: Path) -> list[dict[str, object]]:
    kept = tmp_path / "appended.jsonl"
    if not kept.exists():
        return []
    return [json.loads(line) for line in kept.read_text("utf-8").splitlines()]


def test_handover_answers_reach_one_status_row_after_a_passing_tick(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    code, printed = _tick(tmp_path, monkeypatch, _append_command(tmp_path))
    assert code == 0
    (sent,) = _appended(tmp_path)
    row = str(sent["rows"]).rstrip("\n")
    assert "\n" not in row
    cells = row.split(" | ")
    assert cells[1:4] == ["STATUS", "lane=rsd-arm-outcomes", "state=rsd-versions"]
    for version in ("control", "1.1", "2"):
        (cell,) = [c for c in cells if c.startswith(f"version rsd={version} ")]
        assert "handover_cannot_check=" in cell
    assert any(c.startswith("rsd versions verdict; verdict=none;") for c in cells), (
        cells
    )
    argv = sent["argv"]
    assert isinstance(argv, list)
    assert argv[argv.index("--lane") + 1] == "rsd-arm-outcomes"
    assert argv[argv.index("--host") + 1] == "a-host"
    assert "accepted" in capsys.readouterr().err
    assert "rsd versions row" not in printed


def test_handover_answers_row_not_delivered_ends_the_tick_as_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    code, _ = _tick(tmp_path, monkeypatch, {})
    assert code == 1
    assert "no_command" in capsys.readouterr().err
    code, _ = _tick(tmp_path, monkeypatch, _append_command(tmp_path, 65))
    assert code == 1
    assert "refused" in capsys.readouterr().err


def test_handover_answers_row_is_not_written_by_a_failed_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    code, _ = _tick(tmp_path, monkeypatch, _append_command(tmp_path), loader_code=69)
    assert code != 0
    assert _appended(tmp_path) == []


# --- the job reduction binds a closing row to its own start (OMN-28582) -------------------------

START = datetime(2026, 12, 22, tzinfo=UTC)


def _at(minutes: int) -> str:
    return f"{START + timedelta(minutes=minutes):%Y-%m-%dT%H:%M:%SZ}"


def _start(minutes: int, ticket: int = 4501, extra: str = "") -> str:
    return (
        f"{_at(minutes)} | CLAIM | lane=one | ticket=OMN-{ticket} | rsd=2{extra} | work"
    )


def _close(minutes: int, *cells: str, ticket: str = "ticket=OMN-4501") -> str:
    held = " | ".join(c for c in (ticket, *cells) if c)
    return f"{_at(minutes)} | TERMINAL | lane=one | {held} | outcome=done | done"


def _named(minutes: int, key: str = "closes-CLAIM") -> str:
    return f"{key}={_at(minutes)}"


def _refusals(result: ModelRsdArmOutcomesResult) -> dict[str, int]:
    return {c.reason.value: c.count for c in result.closing_refusals}


def _two_two(result: ModelRsdArmOutcomesResult) -> str:
    return _line(result, "rsd=2 ")


def test_a_stale_reference_leaves_the_other_open_start_alone() -> None:
    late = ("pr=omnimarket#9", "rsd-check=READY")
    rows = [
        _start(0),
        _start(10),
        _close(20, _named(0)),
        _close(60, _named(0), *late),
    ]
    result = _run(rows, [])
    line = _two_two(result)
    assert "jobs=2 open_jobs=1 " in line
    assert "ready_prs=0 " in line
    assert "job_min=20.0 " in line
    assert _refusals(result) == {"already-closed": 1}


def test_a_stale_reference_delivered_twice_counts_once() -> None:
    end = _close(20, _named(0), "req=aaaa")
    result = _run([_start(0), _start(10), end, end], [])
    assert "open_jobs=1 " in _two_two(result)
    assert "job_min=20.0 " in _two_two(result)
    assert _refusals(result) == {}
    assert result.closed_by_name == 1


@pytest.mark.parametrize(
    ("cells", "reason"),
    [
        ((f"closes-CLAIM={_at(5)}",), "unknown-claim"),
        (("closes-CLAIM=latest",), "unknown-claim"),
        (("closes-CLAIM=",), "blank-name"),
        ((f"closes-CLAIM={_at(0)}", f"closes-claim={_at(10)}"), "two-names"),
        ((f"closes-CLAIM={_at(0)}", f"closes-CLAIM={_at(10)}"), "two-names"),
        ((f"closes-CLAIM={_at(90)}",), "future-claim"),
        (("closes-CLAIM=2026-09-01T00:00:00Z",), "not-observed"),
        ((f"closes-CLAIM={_at(0)} lane=another",), "unknown-claim"),
        (("closes=latest",), "unknown-claim"),
        (("closes=",), "blank-name"),
        ((f"closes={_at(0)}", f"closes-CLAIM={_at(10)}"), "two-names"),
        ((f"closes={_at(0)}", f"closes-claim={_at(10)}"), "two-names"),
    ],
)
def test_an_unknown_reference_closes_nothing_and_is_counted(
    cells: tuple[str, ...], reason: str
) -> None:
    result = _run([_start(0), _start(10), _close(20, *cells)], [])
    assert "jobs=2 open_jobs=2 " in _two_two(result)
    assert "job_min=0.0 " in _two_two(result)
    assert _refusals(result) == {reason: 1}
    (unmatched,) = result.unmatched_closing_rows
    assert unmatched.ref == f"{_at(20)} row=3"
    assert any(f"reason={reason} " in line for line in result.lines)


def test_an_unknown_reference_between_two_starts_of_one_instant_is_ambiguous() -> None:
    rows = [_start(0), _start(0, extra=" | host=b"), _close(20, _named(0))]
    result = _run(rows, [])
    assert "jobs=2 open_jobs=2 " in _two_two(result)
    assert _refusals(result) == {"ambiguous-claim": 1}


def test_an_unknown_reference_of_another_run_closes_nothing() -> None:
    rows = [_start(0, extra=" | run=r1"), _close(20, _named(0), "run=r2")]
    result = _run(rows, [])
    assert "open_jobs=1 " in _two_two(result)
    assert _refusals(result) == {"run-mismatch": 1}


def test_a_wrong_ticket_closes_nothing() -> None:
    rows = [
        _start(0),
        _start(10),
        _close(20, _named(0), "pr=omnimarket#9", ticket="ticket=OMN-4999"),
    ]
    result = _run(rows, [])
    assert "open_jobs=2 " in _two_two(result)
    assert "job_min=0.0 " in _two_two(result)
    assert _refusals(result) == {"wrong-ticket": 1}


def test_the_exact_claim_a_name_points_at_closes_and_the_newer_stays_open() -> None:
    rows = [_start(0), _start(10), _close(20, _named(0, "closes-claim"))]
    result = _run(rows, [])
    assert "jobs=2 open_jobs=1 " in _two_two(result)
    assert "job_min=20.0 " in _two_two(result)
    assert (result.closed_by_name, result.closed_unnamed) == (1, 0)


def test_the_exact_claim_a_bare_closes_cell_names_closes_and_the_newer_stays_open() -> (
    None
):
    rows = [_start(0), _start(10), _close(20, _named(0, "closes"))]
    result = _run(rows, [])
    assert "jobs=2 open_jobs=1 " in _two_two(result)
    assert "job_min=20.0 " in _two_two(result)
    assert (result.closed_by_name, result.closed_unnamed) == (1, 0)


@pytest.mark.parametrize("key", ["closes-CLAIM", "closes-claim"])
def test_the_exact_claim_named_by_two_spellings_closes_once(key: str) -> None:
    rows = [_start(0), _start(10), _close(20, _named(0, "closes"), _named(0, key))]
    result = _run(rows, [])
    assert "jobs=2 open_jobs=1 " in _two_two(result)
    assert "job_min=20.0 " in _two_two(result)
    assert _refusals(result) == {}
    assert result.closed_by_name == 1


def test_a_stale_reference_in_a_bare_closes_cell_leaves_the_other_open_start_alone() -> (
    None
):
    named = _named(0, "closes")
    late = ("pr=omnimarket#9", "rsd-check=READY")
    rows = [_start(0), _start(10), _close(20, named), _close(60, named, *late)]
    result = _run(rows, [])
    line = _two_two(result)
    assert "jobs=2 open_jobs=1 " in line
    assert "ready_prs=0 " in line
    assert "job_min=20.0 " in line
    assert _refusals(result) == {"already-closed": 1}


def test_the_exact_claim_supplies_the_ticket_a_named_end_lacks() -> None:
    result = _run([_start(0), _start(10), _close(20, _named(0), ticket="")], [])
    assert "job_min=20.0 " in _two_two(result)
    assert result.closed_by_name == 1


def test_an_unstamped_end_takes_the_newest_open_start_of_its_lane_and_ticket() -> None:
    rows = [_start(0), _start(5), _start(10, ticket=4502), _close(20)]
    result = _run(rows, [])
    assert "jobs=3 open_jobs=2 " in _two_two(result)
    assert "job_min=15.0 " in _two_two(result)
    assert (result.closed_by_name, result.closed_unnamed) == (0, 1)


def test_an_unstamped_end_with_every_start_closed_closes_nothing() -> None:
    late = ("pr=omnimarket#9", "rsd-check=READY")
    result = _run([_start(0), _close(20), _close(60, *late)], [])
    line = _two_two(result)
    assert "jobs=1 open_jobs=0 " in line
    assert "ready_prs=0 " in line
    assert "job_min=20.0 " in line
    assert _refusals(result) == {"no-open-claim": 1}


def test_an_unstamped_end_takes_the_later_row_of_two_starts_at_one_instant() -> None:
    later = f"{_at(0)} | CLAIM | lane=one | ticket=OMN-4501 | rsd=1.1 | work"
    result = _run([_start(0), later, _close(20)], [])
    assert "job_min=20.0 " in _line(result, "rsd=1.1 ")
    assert "job_min=0.0 " in _two_two(result)


@pytest.mark.parametrize(
    ("ticket", "reason"),
    [
        ("", "no-ticket"),
        ("ticket=OMN-4999", "no-open-claim"),
        ("tickets=OMN-4999,OMN-4998", "no-open-claim"),
    ],
)
def test_an_unstamped_end_without_a_start_of_its_ticket_closes_nothing(
    ticket: str, reason: str
) -> None:
    result = _run([_start(0), _close(20, ticket=ticket)], [])
    assert "open_jobs=1 " in _two_two(result)
    assert _refusals(result) == {reason: 1}


def test_an_unstamped_end_of_several_tickets_is_not_read_by_its_first() -> None:
    rows = [_start(0), _close(20, ticket="tickets=OMN-4999,OMN-4501")]
    result = _run(rows, [])
    assert "open_jobs=0 " in _two_two(result)


def test_an_unknown_reference_uses_up_no_start() -> None:
    rows = [
        _start(0),
        _start(10),
        _close(20, "closes-CLAIM=latest"),
        _close(30, _named(10)),
    ]
    result = _run(rows, [])
    assert "open_jobs=1 " in _two_two(result)
    assert "job_min=20.0 " in _two_two(result)
