# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The running count is the hosts' live processes, and an ended lane always gets its ending row (OMN-26673).

2026-12-21T20:15Z to 2026-12-22T00:05Z the fill started 40 lanes; 28 ended by themselves with a stated result and no
TERMINAL, because the runner that writes it had ended with the fill pod, and the fill counted 26 running while 4 ran.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from omnibase_core.validators.no_unguarded_git_subprocess import (
    scrub_git_location_env,
)

from omnimarket.handlers.adapter_host_bash import run_bash
from omnimarket.handlers.handler_packaged_contract_loader import (
    load_packaged_contract_section,
)
from omnimarket.models.lane_settlement import (
    ModelHostRuns,
    ModelLaneHost,
    ModelLaneHosts,
    ModelLaneSettlementBounds,
    ModelLaneSettlementRequest,
    ModelRunEvidence,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.runtime_lane_queue_fill import (
    LaneQueueInputError,
    ModelLaneRows,
    ModelOpenClaim,
    _end_note,
    _end_why,
    lane_rows,
    load_queue_config,
    with_store_limits,
)
from omnimarket.nodes.node_lane_fill_tick_effect.runtime_lane_runs import (
    lane_settler,
    read_host,
)
from omnimarket.nodes.node_lane_settlement_compute.handlers.handler_lane_settlement import (
    HandlerLaneSettlement,
)

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 22, 0, 40, tzinfo=UTC)
BOUNDS = ModelLaneSettlementBounds(
    start_grace_s=180,
    end_grace_s=300,
    read_timeout_s=60,
    connect_timeout_s=8,
    git_timeout_s=15,
    max_parallel_writes=6,
)
PROGRAM = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_lane_fill_tick_effect/lane_run_evidence.py"
)


def _claim(
    lane: str, minutes: int = 60, host: str = "lab-a", run: str = ""
) -> ModelOpenClaim:
    return ModelOpenClaim(
        lane=lane,
        at=NOW - timedelta(minutes=minutes),
        host=host,
        run=run or f"rlane-{lane}-abc123",
        ticket="OMN-1",
    )


def _settle(claims, hosts):
    return HandlerLaneSettlement().handle(
        ModelLaneSettlementRequest(
            claims=tuple(claims), hosts=tuple(hosts), now=NOW, bounds=BOUNDS
        )
    )


def _ended(run: str, outcome: str = "done", **cells: object) -> ModelRunEvidence:
    return ModelRunEvidence(
        run=run, outcome=outcome, ended_at=NOW - timedelta(minutes=20), **cells
    )


def test_the_running_count_is_the_live_processes_and_not_the_claims() -> None:
    hosts = [
        ModelHostRuns(host="lab-a", live=("rlane-q-1-abc123", "rlane-q-9-fff999")),
        ModelHostRuns(host="lab-b"),
    ]
    got = _settle([_claim("q-1"), _claim("q-2"), _claim("q-3", minutes=1)], hosts)
    # q-9 runs with no claim read yet; q-2 has no process; q-3 claimed a minute ago and is still starting.
    assert got.live == 2
    assert got.running == {"q-1", "q-3", "rlane-q-9-fff999"}


def test_an_ended_lane_gets_the_outcome_it_stated_never_died() -> None:
    evidence = _ended(
        "rlane-q-2-abc123",
        "partial",
        delegation="delegated=1 runs=abc",
        pr="omnimarket#7",
        note="AC2 is left",
    )
    got = _settle([_claim("q-2")], [ModelHostRuns(host="lab-a", evidence=(evidence,))])
    (ending,) = got.endings
    assert (ending.lane, ending.outcome) == ("q-2", "partial")
    for cell in (
        "| TERMINAL | lane=q-2 |",
        "ticket=OMN-1",
        "outcome=partial",
        "delegated=1 runs=abc",
        "pr=omnimarket#7",
        "host=lab-a",
        "run=rlane-q-2-abc123",
        "closes-CLAIM=2026-12-21T23:40:00Z",
        "friction=none",
    ):
        assert cell in ending.row
    assert ending.row.startswith("2026-12-22T00:40:00Z | ")
    # The queue sends a partial line once more and its brief continues the pull request.
    row = {"raw_row": ending.row}
    assert _end_why(row) == "ended-partial"
    assert _end_note(row)["pr"] == "omnimarket#7"


def test_a_lane_killed_with_no_result_ends_died_and_names_the_signal_and_its_work() -> (
    None
):
    evidence = ModelRunEvidence(
        run="rlane-q-2-abc123",
        started=True,
        ended_at=NOW - timedelta(minutes=9),
        signal="SIGKILL",
        worktree="omni_worktrees/q-2/omnimarket",
        branch="OMN-1-work",
        pushed=True,
    )
    got = _settle([_claim("q-2")], [ModelHostRuns(host="lab-a", evidence=(evidence,))])
    (ending,) = got.endings
    assert ending.outcome == "died"
    assert "SIGKILL" in ending.row
    assert "worktree=kept:omni_worktrees/q-2/omnimarket:" in ending.row
    assert "branch=OMN-1-work" in ending.row
    row = {"raw_row": ending.row}
    assert _end_why(row) == "ended-died"
    note = _end_note(row)
    assert note["branch"] == "OMN-1-work"
    assert "omni_worktrees/q-2/omnimarket" in note["worktree"]


def test_a_claim_whose_engine_never_started_ends_died_and_says_so() -> None:
    got = _settle(
        [_claim("q-2")],
        [
            ModelHostRuns(
                host="lab-a", evidence=(ModelRunEvidence(run="rlane-q-2-abc123"),)
            )
        ],
    )
    assert got.endings[0].outcome == "died"
    assert "never started" in got.endings[0].row


def test_nothing_is_closed_while_a_host_is_unread_or_the_end_is_fresh() -> None:
    ended = _ended("rlane-q-2-abc123")
    unread = [
        ModelHostRuns(host="lab-a", evidence=(ended,)),
        ModelHostRuns(host="lab-b", unread="ssh exit 255"),
    ]
    got = _settle([_claim("q-2"), _claim("q-4", host="lab-b")], unread)
    assert got.endings == ()
    assert got.running == {"q-4"}  # its own host did not answer, so its slot stays held
    assert got.unread == ("lab-b",)
    # The runner writes its TERMINAL moments after the engine ends: a fresh end is left to it.
    fresh = ended.model_copy(update={"ended_at": NOW - timedelta(seconds=40)})
    got = _settle([_claim("q-2")], [ModelHostRuns(host="lab-a", evidence=(fresh,))])
    assert (got.endings, got.running) == ((), frozenset())


def test_a_lane_on_a_host_outside_the_table_is_never_closed() -> None:
    got = _settle(
        [_claim("q-2", host="elsewhere"), _claim("q-3", minutes=170, host="")],
        [ModelHostRuns(host="lab-a")],
    )
    assert got.endings == ()
    assert "q-2" in got.running


def _world(tmp_path: Path, run: str) -> tuple[Path, Path]:
    ctx = tmp_path / "lab-run/runs" / f"{run}.ctx"
    ctx.mkdir(parents=True)
    talk = tmp_path / ".claude/projects" / f"-runs-{run}"
    talk.mkdir(parents=True)
    return ctx, talk


def _ask(tmp_path: Path, *runs: str) -> dict[str, object]:
    request = {
        "runs": list(runs),
        "runs_dir": "$HOME/lab-run/runs",
        "transcripts_dir": "$HOME/.claude/projects",
        "git_timeout_s": 15,
        "roots": [str(tmp_path / "reg")],
    }
    done = subprocess.run(
        [sys.executable, "-", json.dumps(request)],
        input=PROGRAM.read_text(),
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
        env={"HOME": str(tmp_path), "PATH": os.environ["PATH"]},
    )
    return json.loads(done.stdout)


def _say(text: str, stop: str = "end_turn", at: str = "2026-12-21T23:11:39.000Z"):
    return json.dumps(
        {
            "type": "assistant",
            "timestamp": at,
            "message": {
                "stop_reason": stop,
                "content": [{"type": "text", "text": text}],
            },
        }
    )


def test_the_host_program_reads_a_finished_run_from_its_transcript(
    tmp_path: Path,
) -> None:
    run = "rlane-q-fl20040-1650-95f281"
    ctx, talk = _world(tmp_path, run)
    (ctx / "run.rc").write_text("0\n")
    (ctx / "run.pid").write_text("999999\n")
    (talk / "s.jsonl").write_text(
        _say(
            "No code needed.\nLEFT: AC2\nLANE_RESULT outcome=partial\nDELEGATION delegated=1 runs=97e4"
        )
        + "\n"
    )
    answer = _ask(tmp_path, run)
    (found,) = answer["evidence"]
    evidence = ModelRunEvidence.model_validate(found)
    assert (evidence.outcome, evidence.exit_code) == ("partial", 0)
    assert evidence.delegation == "delegated=1 runs=97e4"
    assert evidence.note == "AC2"
    assert evidence.ended_at == datetime(2026, 12, 21, 23, 11, 39, tzinfo=UTC)


def test_the_host_program_gives_no_outcome_to_a_run_cut_in_a_tool_call(
    tmp_path: Path,
) -> None:
    run = "rlane-q-7-aaaaaa"
    ctx, talk = _world(tmp_path, run)
    (ctx / "run.pid").write_text("999999\n")
    (ctx / "run.rc").write_text("137\n")
    (talk / "s.jsonl").write_text(
        _say("The brief says: LANE_RESULT outcome=done", stop="tool_use") + "\n"
    )
    tree = tmp_path / "reg/omni_worktrees/q-7/omnimarket"
    tree.mkdir(parents=True)
    for args in (
        ["init", "-q", "-b", "OMN-7-x"],
        [
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@example.invalid",
            "commit",
            "-q",
            "--allow-empty",
            "-m",
            "x",
        ],
    ):
        subprocess.run(
            ["git", "-C", str(tree), *args],
            check=True,
            env=scrub_git_location_env(os.environ),
        )
    (found,) = _ask(tmp_path, run)["evidence"]
    evidence = ModelRunEvidence.model_validate(found)
    assert evidence.outcome == ""
    assert (evidence.started, evidence.signal) == (True, "SIGKILL")
    assert (evidence.worktree, evidence.branch, evidence.pushed) == (
        "omni_worktrees/q-7/omnimarket",
        "OMN-7-x",
        False,
    )


def test_the_host_program_lists_a_live_run_and_says_nothing_started_for_an_empty_one(
    tmp_path: Path,
) -> None:
    script = tmp_path / "rlane-q-live-bbbbbb.ctx"
    script.mkdir()
    (script / "run.sh").write_text("sleep 30\n")
    child = subprocess.Popen(["bash", str(script / "run.sh")])
    try:
        answer = _ask(tmp_path, "rlane-q-live-bbbbbb", "rlane-q-none-cccccc")
    finally:
        child.kill()
        child.wait()
    assert "rlane-q-live-bbbbbb" in answer["live"]
    (found,) = answer["evidence"]
    assert found["run"] == "rlane-q-none-cccccc"
    assert found["started"] is False


HOSTS = ModelLaneHosts(
    hosts=(
        ModelLaneHost(name="lab-a", targets=("a.example", "a2.example")),
        ModelLaneHost(name="lab-b", targets=("b.example",)),
    ),
    roots=("/srv/reg",),
)


def _settler(answers, written, *, dry_run=False, refuse=""):
    asked: list[str] = []

    def run(target, _script, **_limits):
        asked.append(target)
        code, body = answers[target]
        return subprocess.CompletedProcess([], code, body, "no route")

    settle = lane_settler(
        {},
        load_packaged_contract_section("node_lane_fill_tick_effect", "lane_runs"),
        {},
        lambda: NOW,
        dry_run=dry_run,
        read_hosts=lambda: HOSTS,
        handler=HandlerLaneSettlement(),
        run=run,
        append=lambda row, request: written.append((row, request)) or refuse,
    )
    return settle, asked


def _lanes(*claims: ModelOpenClaim) -> ModelLaneRows:
    return ModelLaneRows(
        claimed=frozenset(), running=frozenset(), open_claims=tuple(claims)
    )


def test_a_pass_reads_every_host_and_writes_each_missing_ending_once() -> None:
    ended = _ended("rlane-q-2-abc123").model_dump(mode="json")
    answers = {
        "a.example": (255, ""),
        "a2.example": (0, json.dumps({"live": [], "evidence": [ended]})),
        "b.example": (0, json.dumps({"live": ["rlane-q-1-abc123"], "evidence": []})),
    }
    written: list[tuple[str, str]] = []
    settle, asked = _settler(answers, written)
    got = settle(_lanes(_claim("q-2"), _claim("q-1", host="lab-b")))
    assert sorted(asked) == ["a.example", "a2.example", "b.example"]
    assert (got.live, got.running) == (1, {"q-1"})
    settle(_lanes(_claim("q-2")))
    assert len(written) == 2
    assert written[0][1] == written[1][1]  # one request id, so the ledger keeps one row
    dry: list[tuple[str, str]] = []
    assert _settler(answers, dry, dry_run=True)[0](_lanes(_claim("q-2"))).endings
    assert dry == []


def test_a_pass_no_host_answers_refuses_and_a_lost_ending_is_named(
    capsys: pytest.CaptureFixture[str],
) -> None:
    dead = dict.fromkeys(("a.example", "a2.example", "b.example"), (255, ""))
    with pytest.raises(LaneQueueInputError, match="no lab host answered"):
        _settler(dead, [])[0](_lanes(_claim("q-2")))
    ended = _ended("rlane-q-2-abc123").model_dump(mode="json")
    answers = {
        "a.example": (0, json.dumps({"live": [], "evidence": [ended]})),
        "b.example": (0, json.dumps({"live": [], "evidence": []})),
    }
    _settler(answers, [], refuse="append refused: x")[0](_lanes(_claim("q-2")))
    assert "ENDING-LOST q-2: append refused: x" in capsys.readouterr().err


def test_many_endings_are_appended_at_once() -> None:
    """One append took about 19 s in the pod, so 27 endings one after another outlast the pass."""
    runs = [f"q-{n}" for n in range(6)]
    ended = [_ended(f"rlane-{r}-abc123").model_dump(mode="json") for r in runs]
    together = threading.Barrier(6, timeout=10)
    settle = lane_settler(
        {},
        load_packaged_contract_section("node_lane_fill_tick_effect", "lane_runs"),
        {},
        lambda: NOW,
        read_hosts=lambda: HOSTS,
        handler=HandlerLaneSettlement(),
        run=lambda target, _script, **_limits: subprocess.CompletedProcess(
            [],
            0,
            json.dumps(
                {"live": [], "evidence": ended if target == "a.example" else []}
            ),
            "",
        ),
        append=lambda _row, _request: str(together.wait() and ""),
    )
    assert len(settle(_lanes(*(_claim(r) for r in runs))).endings) == 6


def test_a_host_is_asked_through_the_shared_shell_and_the_program_arrives_whole(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The real program through the real ``bash -s``, run here in place of a host."""
    monkeypatch.setenv("HOME", str(tmp_path))
    request = {
        "runs": ["rlane-q-none-cccccc"],
        "runs_dir": "$HOME/lab-run/runs",
        "transcripts_dir": "$HOME/.claude/projects",
        "roots": ["$HOME/it's here"],
        "git_timeout_s": 15,
    }
    got = read_host(
        HOSTS.hosts[1],
        request,
        BOUNDS,
        lambda _target, script, **_limits: run_bash(None, script, timeout=60),
    )
    assert (got.unread, [e.run for e in got.evidence]) == ("", ["rlane-q-none-cccccc"])


def test_the_rows_read_carry_each_open_claims_host_and_run(tmp_path: Path) -> None:
    config = with_store_limits(load_queue_config(str(tmp_path)), {})["lane_rows"]
    marker = config["remote_lane_cell"]

    def row(kind: str, lane: str, minute: int, extra: str = "") -> dict[str, str]:
        stamp = f"2026-12-22T00:{minute:02d}:00Z"
        text = f"{stamp} | {kind} | lane={lane} | ticket=OMN-1 | {extra}"
        return {"row_type": kind, "row_lane": lane, "raw_row": text}

    def claim(lane: str, minute: int, run: str) -> dict[str, str]:
        return row("CLAIM", lane, minute, f"{marker} | host=lab-a | run={run}")

    rows = [
        claim("q-open", 5, "rlane-q-open-aaaaaa"),
        claim("q-ended", 5, "rlane-q-ended-aaaaaa"),
        row("TERMINAL", "q-ended", 9, "outcome=done"),
        # Sent again after its TERMINAL: the second run is open.
        claim("q-again", 5, "rlane-q-again-aaaaaa"),
        row("TERMINAL", "q-again", 9, "outcome=partial"),
        claim("q-again", 20, "rlane-q-again-bbbbbb"),
        row("CLAIM", "by-hand", 5),
    ]
    reader = tmp_path / "reader.py"
    reader.write_text(
        "import json, sys\n"
        f"rows = json.loads({json.dumps(json.dumps(rows))})\n"
        "q = json.load(sys.stdin)\n"
        "keep = [r for r in rows if q['since'] <= r['raw_row'][:20] < q['until']]\n"
        "print(json.dumps({'status': 'ok', 'truncated': False, 'rows': keep}))\n"
    )
    lanes = lane_rows(
        config,
        NOW - timedelta(minutes=40),
        NOW,
        {config["command_env"]: f"{sys.executable} {reader}"},
    )
    assert {(c.lane, c.run, c.host, c.ticket) for c in lanes.open_claims} == {
        ("q-open", "rlane-q-open-aaaaaa", "lab-a", "OMN-1"),
        ("q-again", "rlane-q-again-bbbbbb", "lab-a", "OMN-1"),
    }
