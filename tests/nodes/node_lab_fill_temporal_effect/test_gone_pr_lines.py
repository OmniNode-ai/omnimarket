# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A line whose pull request is merged or closed is retired at plan time, never sent (OMN-27594).

The recorded line is q-redomnima7912-1806c as the queue held it on 2026-12-15: it continued omnimarket#7912, which merged
at 19:38Z. The runner answered ``PLACEMENT ... status=pr-head-unreadable`` and ``NOT-PLACED ... exit=70`` on every send,
and the line returned counted four times (the fill's runs of 18:04Z to 21:10Z).
"""

from __future__ import annotations

import json
import os
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from omnimarket.nodes.node_floor_fill_orchestrator.handlers.handler_floor_fill_work_queue import (
    STATE_DONE,
    STATE_REFUSED,
    HandlerFloorFillWorkQueue,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.store import (
    InMemoryFloorStateStore,
)
from omnimarket.nodes.node_lab_fill_temporal_effect import (
    runtime_lane_queue_fill as fill,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers import gone_pr, lane_queue
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.handler_queue_places import (
    HandlerQueuePlaces,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.placement_verdict import (
    judge,
)
from tests.nodes.node_lab_fill_temporal_effect.complete_reading import plan_tick

pytestmark = pytest.mark.unit

T0 = datetime(2026, 12, 15, 21, 10, tzinfo=UTC)
BOUNDS = lane_queue.ModelLaneQueueBounds(
    shortfall_percent=25,
    max_parallel=2,
    max_attempts=4,
    max_stop_answers_in_a_row=3,
    pool_host="lab",
    settle_seconds=900,
    claim_grace_seconds=900,
    claim_lookback_seconds=10800,
    max_restarts=1,
)
RECORDED_BRIEF = (
    "Red-inventory feed. continues-pr=omnimarket#7912 (OMN-27662: append_criteria write opens its own tracker) is red on "
    "its required checks. Write a failing test first, rebase if behind, push once, Lab line, hand off. If the change is "
    "obsolete (its work merged elsewhere), say so with evidence and stop; never close it."
)
RECORDED_OUTPUT = (
    "DETACHED lane=q-redomnima7912-1806c pid=232362\n"
    "PLACEMENT lane=q-redomnima7912-1806c status=pr-head-unreadable host=none reason=REMOTE-LANE-PR-HEAD-UNREADABLE "
    "omnimarket#7912: the remote shows 0 branches at c985907bf901, so no single head ref\n"
    "NOT-PLACED lane=q-redomnima7912-1806c host=lab exit=70: the runner did not start the lane; place it again\n"
)


def _line(lane: str, ticket: str, repo: str, pr: str, brief: str) -> str:
    return "\t".join(
        (lane, ticket, repo, "lab", pr, brief + "\\nkind: analysis", "sonnet")
    )


def _watcher_state(path: Path, states: dict[str, str]) -> Path:
    path.write_text(
        json.dumps(
            {
                "last_tick": "2026-12-15T21:24:57Z",
                "prs": {
                    pr: {"facts": {"state": state}} for pr, state in states.items()
                },
            }
        ),
        encoding="utf-8",
    )
    return path


class _Lab:
    def __init__(self, *lines: str) -> None:
        self.now = T0
        self.queue = HandlerFloorFillWorkQueue(
            store=InMemoryFloorStateStore(),
            now=lambda: self.now,
            lease_ttl_seconds=600,
        )
        self.queue.enqueue_documents(lane_queue.read_lines("\n".join(lines) + "\n"))

    def plan(
        self, run: str, reader: gone_pr.GonePrReader | None
    ) -> lane_queue.ModelLaneQueuePlan:
        return plan_tick(
            self.queue,
            placer=run,
            room=6,
            claimed=set(),
            now=self.now,
            bounds=BOUNDS,
            gone_pr=reader,
            places=HandlerQueuePlaces(),
        )


def test_the_recorded_exit_70_is_the_runner_s_answer_for_a_branch_that_is_gone() -> (
    None
):
    """Without the plan-time read, the verdict puts the line back counted: the slot is lost four times over."""
    verdict = judge(
        RECORDED_BRIEF,
        "omnimarket#7912",
        70,
        RECORDED_OUTPUT,
        attempts=0,
        max_attempts=4,
    )
    assert (verdict.action, verdict.counted) == ("release", True)
    assert "exit=70" in verdict.reason


def test_a_line_continuing_a_merged_pull_request_is_closed_as_done_and_never_leased(
    tmp_path: Path,
) -> None:
    lab = _Lab(
        _line(
            "q-recorded", "OMN-27662", "omnimarket", "omnimarket#7912", RECORDED_BRIEF
        ),
        _line("q-live", "OMN-1", "omnimarket", "-", "fix a"),
    )
    reader = gone_pr.watcher_reader(
        _watcher_state(tmp_path / "state.json", {"omnimarket#7912": "MERGED"})
    )
    plan = lab.plan("run-1", reader)
    assert plan.take == ("q-live",)
    assert plan.pr_merged == ("q-recorded",)
    row = lab.queue.row("q-recorded") or {}
    assert row["state"] == STATE_DONE
    assert row["reason"].startswith(
        "pr-merged: omnimarket#7912 merged (PR watcher state"
    )
    assert plan.pending == 1


def test_a_line_closed_for_a_merged_pull_request_is_not_reopened_as_never_started(
    tmp_path: Path,
) -> None:
    lab = _Lab(
        _line(
            "q-recorded", "OMN-27662", "omnimarket", "omnimarket#7912", RECORDED_BRIEF
        )
    )
    reader = gone_pr.watcher_reader(
        _watcher_state(tmp_path / "state.json", {"omnimarket#7912": "MERGED"})
    )
    lab.plan("run-1", reader)
    lab.now = T0 + timedelta(seconds=3000)
    later = lab.plan("run-2", reader)
    assert (later.never_started, later.gave_up, later.take) == ((), (), ())
    assert (lab.queue.row("q-recorded") or {})["state"] == STATE_DONE


def test_a_line_continuing_a_closed_pull_request_is_refused_once_with_its_reason(
    tmp_path: Path,
) -> None:
    lab = _Lab(
        _line(
            "q-closed",
            "OMN-2",
            "omnibase_infra",
            "omnibase_infra#6746",
            "continues-pr=omnibase_infra#6746 redo it",
        )
    )
    reader = gone_pr.watcher_reader(
        _watcher_state(tmp_path / "state.json", {"omnibase_infra#6746": "CLOSED"})
    )
    plan = lab.plan("run-1", reader)
    assert (plan.take, plan.pr_closed) == ((), ("q-closed",))
    row = lab.queue.row("q-closed") or {}
    assert row["state"] == STATE_REFUSED
    assert row["reason"].startswith(
        "stale: omnibase_infra#6746 closed (PR watcher state"
    )
    again = lab.plan("run-2", reader)
    assert (again.take, again.pr_closed, again.pending) == ((), (), 0)


def test_a_line_continuing_in_its_brief_and_pr_cell_is_read(tmp_path: Path) -> None:
    lab = _Lab(
        _line(
            "q-brief",
            "OMN-3",
            "omnimarket",
            "omnimarket#1",
            "continues-pr=omnimarket#1 go on",
        )
    )
    reader = gone_pr.watcher_reader(
        _watcher_state(tmp_path / "state.json", {"omnimarket#1": "MERGED"})
    )
    assert lab.plan("run-1", reader).pr_merged == ("q-brief",)


def test_an_open_unknown_cited_or_superseded_pull_request_keeps_the_line(
    tmp_path: Path,
) -> None:
    lab = _Lab(
        _line("q-open", "OMN-1", "omnimarket", "omnimarket#10", "continue"),
        _line("q-unknown", "OMN-2", "omnimarket", "omnimarket#11", "continue"),
        _line(
            "q-cited",
            "OMN-3",
            "omnimarket",
            "omnimarket#12",
            "continues-pr=omnimarket#12 supersedes-pr=omnibase_infra#6746 cites-pr=omnibase_infra#6746 see omnimarket#99",
        ),
    )
    reader = gone_pr.watcher_reader(
        _watcher_state(
            tmp_path / "state.json",
            {
                "omnimarket#10": "OPEN",
                "omnimarket#12": "OPEN",
                "omnibase_infra#6746": "CLOSED",
                "omnimarket#99": "MERGED",
            },
        )
    )
    plan = lab.plan("run-1", reader)
    assert plan.take == ("q-open", "q-unknown", "q-cited")
    assert (plan.pr_merged, plan.pr_closed) == ((), ())


def test_a_plan_with_no_reader_or_no_state_file_retires_nothing(tmp_path: Path) -> None:
    lab = _Lab(_line("q-a", "OMN-1", "omnimarket", "omnimarket#7912", RECORDED_BRIEF))
    assert lab.plan("run-1", None).take == ("q-a",)
    lab = _Lab(_line("q-a", "OMN-1", "omnimarket", "omnimarket#7912", RECORDED_BRIEF))
    absent = gone_pr.watcher_reader(tmp_path / "absent.json")
    assert lab.plan("run-1", absent).take == ("q-a",)
    broken = tmp_path / "broken.json"
    broken.write_text("{not json", encoding="utf-8")
    lab = _Lab(_line("q-a", "OMN-1", "omnimarket", "omnimarket#7912", RECORDED_BRIEF))
    assert lab.plan("run-1", gone_pr.watcher_reader(broken)).take == ("q-a",)


def _git(clone: Path, *args: str) -> None:
    subprocess.run(
        [
            "git",
            "-C",
            str(clone),
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@example.invalid",
            *args,
        ],
        check=True,
        capture_output=True,
        env=scrub_git_location_env(os.environ),
    )


def test_a_merge_is_read_from_the_squash_commit_in_the_registry_clone(
    tmp_path: Path,
) -> None:
    clone = tmp_path / "omnimarket"
    clone.mkdir()
    _git(clone, "init", "-b", "dev")
    _git(
        clone,
        "commit",
        "--allow-empty",
        "-m",
        "OMN-27662: append_criteria write opens its own tracker (#7912)",
    )
    _git(
        clone,
        "commit",
        "--allow-empty",
        "-m",
        "OMN-1: mentions (#7913) in the middle of a subject line",
    )
    _git(clone, "update-ref", "refs/remotes/origin/dev", "HEAD")
    reader = gone_pr.clone_reader(
        tmp_path, ["origin/dev", "origin/main"], log_limit=100, timeout_seconds=20
    )
    merged = reader("omnimarket#7912")
    assert merged is not None
    assert (merged.state, merged.source) == ("merged", "canonical clone omnimarket")
    assert reader("omnimarket#7913") is None
    assert reader("omnimarket#1") is None
    assert reader("unclonedrepo#560") is None, (
        "a repository with no clone is unknown, not gone"
    )
    assert reader("-") is None


def test_the_watcher_answers_before_the_clone(tmp_path: Path) -> None:
    state = _watcher_state(tmp_path / "state.json", {"omnimarket#5": "CLOSED"})
    reader = gone_pr.chained(
        gone_pr.watcher_reader(state),
        gone_pr.clone_reader(tmp_path, ["origin/dev"], log_limit=10, timeout_seconds=5),
    )
    gone = reader("omnimarket#5")
    assert gone is not None
    assert gone.state == "closed"


def test_the_contract_declares_where_the_plan_reads_a_request_s_state(
    tmp_path: Path,
) -> None:
    config = fill.load_queue_config(str(tmp_path))
    block = config["pr_state"]
    assert block["watcher_state"] == f"{tmp_path}/.claude_scratch/pr-watcher/state.json"
    assert block["clone_root"] == str(tmp_path)
    reader = gone_pr.reader_from_config(block)
    assert reader("omnimarket#7912") is None


def test_the_sweep_verb_refuses_the_queued_lines_of_gone_requests_and_a_dry_run_writes_nothing(
    tmp_path: Path,
) -> None:
    store = InMemoryFloorStateStore()
    queue = HandlerFloorFillWorkQueue(
        store=store, now=lambda: T0, lease_ttl_seconds=600
    )
    queue.enqueue_documents(
        lane_queue.read_lines(
            "\n".join(
                [
                    _line(
                        "q-merged",
                        "OMN-1",
                        "omnimarket",
                        "omnimarket#7912",
                        RECORDED_BRIEF,
                    ),
                    _line(
                        "q-closed",
                        "OMN-2",
                        "omnibase_infra",
                        "omnibase_infra#6746",
                        "go on",
                    ),
                    _line("q-open", "OMN-3", "omnimarket", "omnimarket#10", "go on"),
                    _line("q-none", "OMN-4", "omnimarket", "-", "go on"),
                ]
            )
            + "\n"
        )
    )
    state = _watcher_state(
        tmp_path / "state.json",
        {
            "omnimarket#7912": "MERGED",
            "omnibase_infra#6746": "CLOSED",
            "omnimarket#10": "OPEN",
        },
    )

    def run(*extra: str) -> dict[str, object]:
        import argparse
        import io
        from contextlib import redirect_stdout

        parser = argparse.ArgumentParser()
        parser.add_argument("verb")
        fill.add_arguments(parser, "queue-retire-gone-prs")
        args = parser.parse_args(
            [
                "queue-retire-gone-prs",
                "--registry-root",
                str(tmp_path),
                "--state-file",
                str(state),
                *extra,
            ]
        )
        out = io.StringIO()
        with redirect_stdout(out):
            assert fill.run_verb(args, store=store, environ={}) == 0
        parsed: dict[str, object] = json.loads(out.getvalue())
        return parsed

    dry = run("--dry-run")
    assert (dry["merged"], dry["closed"], dry["kept"]) == (
        ["q-merged"],
        ["q-closed"],
        2,
    )
    assert len(queue.pending()) == 4
    done = run()
    assert (done["merged"], done["closed"]) == (["q-merged"], ["q-closed"])
    assert queue.pending() == ("q-open", "q-none")
    assert (queue.row("q-merged") or {})["state"] == STATE_DONE
    assert (queue.row("q-closed") or {})["state"] == STATE_REFUSED
    assert run()["merged"] == []
