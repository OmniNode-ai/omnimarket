# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lane queue fill (OMN-26962): no line lost, none sent twice, every refusal named or repaired."""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from omnimarket.nodes.node_floor_fill_orchestrator.handlers.handler_floor_fill_work_queue import (
    HandlerFloorFillWorkQueue,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.store import (
    InMemoryFloorStateStore,
)
from omnimarket.nodes.node_lab_fill_temporal_effect import (
    runtime_lab_fill_temporal as runtime,
)
from omnimarket.nodes.node_lab_fill_temporal_effect import (
    runtime_lane_queue_fill as fill,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers import lane_queue
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.placement_verdict import (
    judge,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.lab_fill_bounds import (
    schedule_execution_timeout,
)

pytestmark = pytest.mark.unit

T0 = datetime(2026, 12, 14, 20, 0, tzinfo=UTC)
QUEUE = (
    "# a comment line is not a lane\n"
    "q-a\tOMN-1\tomnimarket\tlab\t-\tfix a\\nROUTE: x\tsonnet\n"
    "q-b\tOMN-1\tomnimarket\tlab\t-\tsame ticket, later\t\n"
    "q-c\tOMN-2\tomnibase_core\tlab\tomnibase_core#7\tcontinue c after omnimarket#9\tsonnet\n"
    "\n"
    "q-d\tOMN-3\tomnimarket\tlab\t-\tfix d\tsonnet\n"
)
BOUNDS = lane_queue.ModelLaneQueueBounds(
    max_per_tick=6,
    max_parallel=2,
    max_attempts=3,
    settle_seconds=900,
    claim_grace_seconds=900,
    claim_lookback_seconds=10800,
    max_restarts=1,
)


class _Lab:
    """The shared queue, a clock and the lanes that claimed: what outlives any one worker."""

    def __init__(self) -> None:
        self.now = T0
        self.claimed: set[str] = set()
        self.sent: list[str] = []
        self.queue = HandlerFloorFillWorkQueue(
            store=InMemoryFloorStateStore(),
            now=lambda: self.now,
            lease_ttl_seconds=600,
        )
        self.queue.enqueue_documents(lane_queue.read_lines(QUEUE))

    def plan(self, run: str, room: int = 6) -> lane_queue.ModelLaneQueuePlan:
        return lane_queue.plan_tick(
            self.queue,
            placer=run,
            room=room,
            claimed=self.claimed,
            now=self.now,
            bounds=BOUNDS,
        )

    def launch(
        self,
        plan: lane_queue.ModelLaneQueuePlan,
        place: Callable[[lane_queue.ModelLaneQueueLine], tuple[int, str] | None]
        | None = None,
    ) -> dict[str, str]:
        def good(line: lane_queue.ModelLaneQueueLine) -> tuple[int, str]:
            self.sent.append(line.lane)
            self.claimed.add(line.lane)
            return 0, f"PLACED lane={line.lane}"

        result = lane_queue.launch_tick(plan, self.queue, place or good, BOUNDS)
        return {p.lane: p.outcome for p in result.placements}


def test_the_plan_takes_one_line_per_ticket_in_queue_order_up_to_the_room() -> None:
    lab = _Lab()
    assert lab.plan("run-1", room=2).take == ("q-a", "q-c")
    assert lab.plan("run-2", room=0).take == ()


def test_every_placed_line_is_sent_once_and_the_next_run_takes_the_rest() -> None:
    lab = _Lab()
    assert lab.launch(lab.plan("run-1")) == {
        "q-a": "placed",
        "q-c": "placed",
        "q-d": "placed",
    }
    second = lab.plan("run-2")
    assert second.take == ("q-b",)
    lab.launch(second)
    assert lab.plan("run-3").take == ()
    assert sorted(lab.sent) == ["q-a", "q-b", "q-c", "q-d"]


def test_a_plan_step_run_again_resumes_the_leases_its_run_holds() -> None:
    lab = _Lab()
    first = lab.plan("run-1", room=2)
    assert lab.plan("run-1", room=2).take == first.take
    assert lab.plan("run-2", room=6).take == ("q-b", "q-d")


def test_a_worker_lost_in_mid_placement_sends_no_line_twice() -> None:
    """The launch step dies after the runner started q-a: neither its repeat nor the next run may start q-a again."""
    lab = _Lab()
    plan = lab.plan("run-1", room=1)

    class _WorkerLostError(Exception):
        pass

    def lost(line: lane_queue.ModelLaneQueueLine) -> tuple[int, str]:
        lab.sent.append(line.lane)
        raise _WorkerLostError

    with pytest.raises(_WorkerLostError):
        lab.launch(plan, lost)
    assert lab.launch(plan) == {"q-a": "unsettled"}
    lab.now = T0 + timedelta(seconds=700)
    later = lab.plan("run-2")
    assert "q-a" not in later.take
    assert later.unsettled == ("q-a",)
    # The runner outlived the worker and its lane claimed: the next plan closes the line.
    lab.claimed.add("q-a")
    assert lab.plan("run-3").already_claimed == ("q-a",)
    assert lab.sent == ["q-a"]


def test_a_send_that_left_no_lane_is_tried_again_once_the_settle_time_has_passed() -> (
    None
):
    lab = _Lab()
    assert lab.launch(lab.plan("run-1", room=1), lambda _line: None) == {
        "q-a": "unsettled"
    }
    lab.now = T0 + timedelta(seconds=901)
    again = lab.plan("run-2", room=1)
    assert again.take == ("q-a",)
    assert lab.launch(again) == {"q-a": "placed"}


def test_a_line_another_fill_sent_is_closed_and_not_sent() -> None:
    lab = _Lab()
    lab.claimed.add("q-a")
    plan = lab.plan("run-1")
    assert plan.never_started == ()
    assert "q-a" not in plan.take


def test_a_placed_line_whose_lane_never_claimed_is_named_and_sent_once_more() -> None:
    lab = _Lab()
    lab.launch(lab.plan("run-1", room=1), lambda _line: (0, "PLACED"))
    lab.now = T0 + timedelta(seconds=901)
    second = lab.plan("run-2", room=1)
    assert (second.never_started, second.take) == (("q-a",), ("q-a",))
    lab.launch(second, lambda _line: (0, "PLACED"))
    lab.now = T0 + timedelta(seconds=1900)
    third = lab.plan("run-3", room=0)
    assert (third.never_started, third.gave_up) == ((), ("q-a",))
    assert (lab.queue.row("q-a") or {})["reason"] == "never-started after 2 sends"


def test_no_free_host_puts_every_line_back_without_spending_an_attempt() -> None:
    lab = _Lab()
    serial = BOUNDS.model_copy(update={"max_parallel": 1})
    plan = lab.plan("run-1")
    calls: list[str] = []

    def full(line: lane_queue.ModelLaneQueueLine) -> tuple[int, str]:
        calls.append(line.lane)
        return 75, "NOT-PLACED exit=75"

    result = lane_queue.launch_tick(plan, lab.queue, full, serial)
    assert result.placed == 0
    assert calls == ["q-a"]
    assert lab.queue.row("q-a") is not None
    assert (lab.queue.row("q-a") or {})["attempts"] == 0
    assert lab.plan("run-2").take == plan.take


@pytest.mark.parametrize(
    ("output", "added"),
    [
        (
            "REFUSED OMN-4 is Done: write `ticket-state-ack=OMN-4:Done` after reading",
            "ticket-state-ack=OMN-4:Done",
        ),
        (
            "REFUSED OMN-1 has a merged implementation (omnimarket#3)",
            "ticket-state-ack=OMN-1:merged",
        ),
        (
            "REFUSED the Task names open pull request omnimarket#8",
            "cites-pr=omnimarket#8",
        ),
        (
            "REFUSED open pull request omnimarket#8 (draft) already covers this change by ticket OMN-1",
            "continues-pr=omnimarket#8",
        ),
    ],
)
def test_a_refusal_that_names_its_fix_is_repaired_and_sent_again(
    output: str, added: str
) -> None:
    verdict = judge("fix a", "-", 3, output, attempts=0, max_attempts=3)
    assert verdict.action == "release"
    assert verdict.brief == f"fix a\n{added}"
    # The same refusal on the repaired brief names nothing new, so it ends by name instead of looping.
    again = judge(verdict.brief, verdict.pr, 3, output, attempts=1, max_attempts=3)
    assert again.action == "refuse"


def test_a_refusal_with_no_fix_ends_the_line_with_the_runner_s_words() -> None:
    lab = _Lab()
    plan = lab.plan("run-1", room=1)
    said = "REFUSED MAC-BOUND the task has a step that runs on this Mac"
    assert lab.launch(plan, lambda _line: (3, said)) == {"q-a": "refuse"}
    assert (lab.queue.row("q-a") or {})["reason"] == said


def test_a_passing_refusal_waits_and_a_line_out_of_attempts_is_refused() -> None:
    held = "REFUSED OMN-1 is held by lane other"
    assert judge("b", "-", 3, held, attempts=0, max_attempts=3).delay_seconds == 1800
    assert judge("b", "-", 3, held, attempts=2, max_attempts=3).action == "refuse"
    stale = judge("b", "-", 3, "REFUSED stale: a row", attempts=0, max_attempts=3)
    assert (stale.action, stale.delay_seconds) == ("release", 0)
    placing = judge("b", "-", 3, "PLACING lane=q-a", attempts=0, max_attempts=3)
    assert placing.action == "placed"


def test_the_brief_continues_its_own_pull_request_and_cites_the_others() -> None:
    line = lane_queue.parse_line(QUEUE.splitlines()[3])
    assert lane_queue.task_text(line).splitlines()[1:] == [
        "continues-pr=omnibase_core#7",
        "cites-pr=omnimarket#9",
    ]


def test_a_load_names_a_bad_line_and_two_lines_of_one_name() -> None:
    with pytest.raises(lane_queue.LaneQueueError, match="columns"):
        lane_queue.read_lines("q-x\tOMN-1\tomnimarket")
    with pytest.raises(lane_queue.LaneQueueError, match="two different lines"):
        lane_queue.read_lines(QUEUE + "q-a\tOMN-9\tomnimarket\tlab\t-\tother\t\n")


def test_a_stored_line_reads_back_as_the_line_that_was_loaded() -> None:
    for text in lane_queue.read_lines(QUEUE).values():
        line = lane_queue.parse_line(text)
        assert lane_queue.parse_line(line.raw) == line


def test_the_schedule_runs_the_queue_verbs_under_a_bound_shorter_than_its_interval(
    tmp_path: Path,
) -> None:
    plan = runtime.build_queue_plan(
        runtime.load_config(),
        task_queue="q",
        python=sys.executable,
        registry_root=str(tmp_path),
        overlay_roots="/roots",
    )
    assert plan.plan_argv[2:4] == (runtime.THIS_MODULE, "queue-plan")
    assert plan.launch_argv[2:4] == (runtime.THIS_MODULE, "queue-place")
    cfg = fill.load_queue_config(str(tmp_path))
    every = timedelta(seconds=cfg["interval_seconds"])
    bound = schedule_execution_timeout(every)
    assert timedelta(seconds=plan.activity_timeout_seconds) < bound < every


def _run(
    argv: list[str], store: InMemoryFloorStateStore, environ: dict[str, str]
) -> int:
    import argparse

    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="verb", required=True)
    for verb in fill.VERBS:
        fill.add_arguments(sub.add_parser(verb), verb)
    return fill.run_verb(parser.parse_args(argv), store=store, environ=environ)


def test_load_and_read_count_both_sides_and_a_plan_without_settings_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store = InMemoryFloorStateStore()
    source = tmp_path / "queue.tsv"
    source.write_text(QUEUE, encoding="utf-8")
    root = ["--registry-root", str(tmp_path)]
    assert _run(["queue-load", "--file", str(source), "--held", *root], store, {}) == 0
    assert json.loads(capsys.readouterr().out) == {"read": 4, "added": 4, "stored": 4}
    assert _run(["queue-read", *root], store, {}) == 0
    assert json.loads(capsys.readouterr().out) == {"counts": {"held": 4}}
    step = {fill.ENV_STEP_KEY: "run-1/plan"}
    assert _run(["queue-plan", *root], store, step) == fill.EXIT_INPUT_UNAVAILABLE
    assert "placement-settings" in capsys.readouterr().err


def _row(kind: str, lane: str, cells: str = "") -> dict[str, str]:
    return {
        "row_type": kind,
        "row_lane": lane,
        # Stamped now: the plan reads the real clock, and a CLAIM older than a lane's life holds no room.
        "raw_row": f"{datetime.now(UTC):%Y-%m-%dT%H:%M:%SZ} | {kind} | lane={lane} | {cells}",
    }


def _reader(tmp_path: Path, rows: list[dict[str, str]], *, truncated: bool) -> str:
    answer = {"status": "ok", "truncated": truncated, "rows": rows}
    reader = tmp_path / "reader.py"
    reader.write_text(f"import json\nprint(json.dumps({answer!r}))\n")
    return f"{sys.executable} {reader}"


def test_a_lane_read_that_is_not_whole_refuses_the_pass(tmp_path: Path) -> None:
    cfg = fill.load_queue_config(str(tmp_path))["lane_rows"]
    command = _reader(tmp_path, [], truncated=True)
    with pytest.raises(fill.LaneQueueInputError, match="truncated=True"):
        fill.lane_rows(cfg, T0, T0 + timedelta(hours=1), {cfg["command_env"]: command})
    with pytest.raises(fill.LaneQueueInputError, match="is not set"):
        fill.lane_rows(cfg, T0, T0 + timedelta(hours=1), {})
    slow = tmp_path / "slow.py"
    slow.write_text("import sys\nsys.exit('Error: read refused (TimeoutError)')\n")
    with pytest.raises(fill.LaneQueueInputError, match=r"refused \(TimeoutError\)"):
        fill.lane_rows(
            cfg,
            T0,
            T0 + timedelta(hours=1),
            {cfg["command_env"]: f"{sys.executable} {slow}"},
        )


def test_the_room_is_the_ceiling_less_the_remote_lanes_still_running(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cfg = fill.load_queue_config(str(tmp_path))["lane_rows"]
    remote = cfg["remote_lane_cell"]
    rows = [
        _row("CLAIM", "q-x", remote),
        _row("CLAIM", "q-y", remote),
        _row("TERMINAL", "q-y"),
        _row("CLAIM", "q-a", remote),
        _row("TERMINAL", "q-a"),
        _row("CLAIM", "not-remote"),
    ]
    environ = {
        cfg["command_env"]: _reader(tmp_path, rows, truncated=False),
        fill.ENV_STEP_KEY: "run-1/plan",
    }
    store = InMemoryFloorStateStore()
    queue_file = tmp_path / "queue.tsv"
    queue_file.write_text(QUEUE, encoding="utf-8")
    settings = tmp_path / "settings.json"
    settings.write_text(
        lane_queue.ModelLaneQueueSettings(
            max_running_lanes=2,
            runner="/runner.py",
            place_flags=("--parent", "p"),
            secret_folder="/folder",
            secret_names=(),
        ).model_dump_json()
    )
    root = ["--registry-root", str(tmp_path)]
    assert _run(["queue-load", "--file", str(queue_file), *root], store, {}) == 0
    assert _run(["queue-settings", "--file", str(settings), *root], store, {}) == 0
    capsys.readouterr()
    assert _run(["queue-plan", *root], store, environ) == 0
    plan = lane_queue.ModelLaneQueuePlan.model_validate_json(capsys.readouterr().out)
    assert (plan.room, plan.already_claimed) == (1, ("q-a",))
    assert plan.take == ("q-b",)


def test_a_remote_claim_older_than_a_lane_s_life_does_not_hold_room(
    tmp_path: Path,
) -> None:
    """A lane that died before its runner wrote a TERMINAL held room for the whole lookback: 66 counted, 15 ran."""
    cfg = fill.load_queue_config(str(tmp_path))["lane_rows"]
    remote = cfg["remote_lane_cell"]
    life = timedelta(seconds=int(cfg["running_life_seconds"]))
    until = T0 + timedelta(hours=3)

    def claim(lane: str, at: datetime) -> dict[str, str]:
        stamp = at.strftime("%Y-%m-%dT%H:%M:%SZ")
        return {
            "row_type": "CLAIM",
            "row_lane": lane,
            "raw_row": f"{stamp} | CLAIM | lane={lane} | {remote}",
        }

    rows = [
        claim("q-dead", until - life - timedelta(minutes=1)),
        claim("q-live", until - life + timedelta(minutes=1)),
    ]
    environ = {cfg["command_env"]: _reader(tmp_path, rows, truncated=False)}
    lanes = fill.lane_rows(cfg, until - timedelta(hours=1), until, environ)
    assert lanes.claimed == {"q-dead", "q-live"}
    assert lanes.running == {"q-live"}
    assert life <= timedelta(seconds=int(cfg["window_seconds"])) * 3


def test_a_placement_runs_in_its_own_scope_and_its_runner_stays_on_this_host(
    tmp_path: Path,
) -> None:
    """A worker restart must not end the lanes' supervisors, and PLACED must mean a host took the lane."""
    cfg = fill.load_queue_config(str(tmp_path))
    record = tmp_path / "record.py"
    record.write_text(
        "import json, os, sys\n"
        "print(json.dumps([sys.argv[1:], os.environ['ONEX_REMOTE_LANE_HOST_RUNNER']]))\n"
    )
    assert cfg["launch_prefix"][:3] == ["systemd-run", "--user", "--scope"]
    settings = lane_queue.ModelLaneQueueSettings(
        max_running_lanes=2,
        runner=str(record),
        place_flags=("--parent", "p"),
        secret_folder="/folder",
        secret_names=(),
    )
    here = {**cfg, "launch_prefix": [], "runner_python": sys.executable}
    line = lane_queue.parse_line(QUEUE.splitlines()[3])
    answer = fill.runner_placer(here, settings, {})(line)
    assert answer is not None
    argv, host_runner = json.loads(answer[1])
    assert (answer[0], host_runner) == (0, "0")
    assert argv[:3] == ["place", "--lane", "q-c"]
    assert argv[-5:] == [
        "p",
        "--continues-pr",
        "omnibase_core#7",
        "--start-arg=--pr",
        "--start-arg=omnibase_core#7",
    ]


def test_the_lookback_is_read_one_window_at_a_time_and_joined(tmp_path: Path) -> None:
    """The ledger node refuses an answer over its byte bound, so no single read may cover the whole lookback."""
    cfg = fill.load_queue_config(str(tmp_path))["lane_rows"]
    reader = tmp_path / "windows.py"
    reader.write_text(
        "import json, sys\n"
        "q = json.load(sys.stdin)\n"
        "lane = q['since'][11:13] + '-' + q['until'][11:13]\n"
        f"raw = {cfg['remote_lane_cell']!r}\n"
        "row = {'row_type': 'CLAIM', 'row_lane': lane, 'raw_row': raw}\n"
        "print(json.dumps({'status': 'ok', 'truncated': False, 'rows': [row]}))\n"
    )
    environ = {cfg["command_env"]: f"{sys.executable} {reader}"}
    lanes = fill.lane_rows(cfg, T0, T0 + timedelta(hours=3), environ)
    assert lanes.claimed == lanes.running == {"20-21", "21-22", "22-23"}


def test_a_fault_of_the_fill_s_own_host_puts_every_line_back_and_stops_the_run() -> (
    None
):
    """uv was not on the runner's PATH: three good lines were refused for a fault no line could fix."""
    lab = _Lab()
    said = "PLACEMENT lane=q-a status=prerequisite-unavailable host=none reason=REMOTE-LANE-PREREQUISITE-REFUSED uv"
    serial = BOUNDS.model_copy(update={"max_parallel": 1})
    plan = lab.plan("run-1")
    result = lane_queue.launch_tick(plan, lab.queue, lambda _line: (2, said), serial)
    assert [p.outcome for p in result.placements] == ["release"] * 3
    assert result.placements[0].reason.startswith("PLACEMENT lane=q-a")
    assert result.placements[1].reason == lane_queue.RUN_STOPPED
    assert lab.plan("run-2").take == plan.take


def _refusal_of_the_line_s_own_brief(reason: str) -> Callable[..., tuple[int, str]]:
    """The runner's answer when q-a's own brief is refused: status prerequisite-unavailable, exit 2; every other line places."""
    said = (
        "PLACEMENT lane=q-a status=prerequisite-unavailable host=none "
        f"reason=REMOTE-LANE-PREREQUISITE-REFUSED {reason}"
    )

    def place(line: lane_queue.ModelLaneQueueLine) -> tuple[int, str]:
        if line.lane == "q-a":
            return 2, said
        return 0, f"PLACED lane={line.lane}"

    return place


@pytest.mark.parametrize(
    "reason",
    [
        "REMOTE-LANE-INPUT-MISSING reports/report.md",
        "conflicting host prerequisites: Required host lab, Host-local inputs on mac",
        "Required host must name one pool host",
        "Host-local inputs are not on the lab",
    ],
)
def test_a_line_s_own_brief_refusal_settles_that_line_refused_and_leaves_the_run_going(
    reason: str,
) -> None:
    """A report path only the Mac holds was leased and refused six times: no retry fixes the brief, and the host is fine."""
    lab = _Lab()
    serial = BOUNDS.model_copy(update={"max_parallel": 1})
    plan = lab.plan("run-1")
    result = lane_queue.launch_tick(
        plan, lab.queue, _refusal_of_the_line_s_own_brief(reason), serial
    )
    by_lane = {p.lane: p for p in result.placements}
    assert by_lane["q-a"].outcome == "refuse"
    assert by_lane["q-a"].reason.startswith("PLACEMENT lane=q-a")
    assert reason in by_lane["q-a"].reason
    assert by_lane["q-c"].outcome == "placed"
    assert by_lane["q-d"].outcome == "placed"
    assert "q-a" not in lab.plan("run-2").take


def test_the_runner_s_path_holds_the_host_s_own_tools(tmp_path: Path) -> None:
    path = fill.load_queue_config(str(tmp_path))["place_environment"]["PATH"]
    assert f"{Path.home()}/.local/bin" in path.split(":")


def test_settings_that_give_the_runner_a_second_ledger_are_refused() -> None:
    """Five lanes' CLAIM rows went to a file on the host because the runner was given a ledger place did not know."""
    with pytest.raises(ValueError, match="never a second"):
        lane_queue.ModelLaneQueueSettings(
            max_running_lanes=2,
            runner="/runner.py",
            place_flags=("--parent", "p", "--start-arg=--ledger", "--start-arg=/x"),
            secret_folder="/folder",
            secret_names=(),
        )


CRASH_TEXT = "remote lane on h1 ended status=crashed engine_rc=None; receipt r.json"


def _stamp(at: datetime) -> str:
    return at.strftime("%Y-%m-%dT%H:%M:%SZ")


def _ledger_row(
    kind: str, lane: str, at: datetime, cells: str, text: str = ""
) -> dict[str, str]:
    tail = f" | {text}" if text else ""
    return {
        "row_type": kind,
        "row_lane": lane,
        "raw_row": f"{_stamp(at)} | {kind} | lane={lane} | {cells}{tail}",
    }


def _plan_after(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    rows: list[dict[str, str]],
    *,
    restarts: int = 0,
) -> tuple[lane_queue.ModelLaneQueuePlan, InMemoryFloorStateStore]:
    """The queue-plan verb over a store whose q-a was placed an hour ago and closed, with ``rows`` as the ledger."""
    cfg = fill.load_queue_config(str(tmp_path))["lane_rows"]
    store = InMemoryFloorStateStore()
    root = ["--registry-root", str(tmp_path)]
    source = tmp_path / "queue.tsv"
    source.write_text(QUEUE, encoding="utf-8")
    settings = tmp_path / "settings.json"
    settings.write_text(
        lane_queue.ModelLaneQueueSettings(
            max_running_lanes=6,
            runner="/runner.py",
            place_flags=("--parent", "p"),
            secret_folder="/folder",
            secret_names=(),
        ).model_dump_json()
    )
    assert _run(["queue-load", "--file", str(source), *root], store, {}) == 0
    assert _run(["queue-settings", "--file", str(settings), *root], store, {}) == 0
    sent_at = datetime.now(UTC) - timedelta(hours=1)
    queue = HandlerFloorFillWorkQueue(
        store=store, now=lambda: sent_at, lease_ttl_seconds=600
    )
    for _ in range(restarts + 1):
        assert queue.lease("q-a", "old-run")
        assert queue.complete("q-a", "old-run")
        if _ < restarts:
            assert queue.reopen("q-a", "crashed")
    environ = {
        cfg["command_env"]: _reader(tmp_path, rows, truncated=False),
        fill.ENV_STEP_KEY: "run-1/plan",
    }
    capsys.readouterr()
    assert _run(["queue-plan", *root], store, environ) == 0
    plan = lane_queue.ModelLaneQueuePlan.model_validate_json(capsys.readouterr().out)
    return plan, store


def _state(store: InMemoryFloorStateStore) -> str:
    queue = HandlerFloorFillWorkQueue(
        store=store, now=lambda: datetime.now(UTC), lease_ttl_seconds=600
    )
    return str((queue.row("q-a") or {}).get("state"))


def _terminal(at: datetime, outcome: str, text: str = CRASH_TEXT) -> dict[str, str]:
    cells = f"outcome={outcome}" if outcome else "friction=none"
    return _ledger_row("TERMINAL", "q-a", at, cells, text)


def _claim(at: datetime) -> dict[str, str]:
    return _ledger_row("CLAIM", "q-a", at, "ticket=OMN-1")


def test_a_lane_that_claimed_and_then_crashed_is_sent_again_once(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    now = datetime.now(UTC)
    rows = [
        _claim(now - timedelta(minutes=50)),
        _terminal(now - timedelta(minutes=40), "failed"),
    ]
    plan, store = _plan_after(tmp_path, capsys, rows)
    assert "q-a" in plan.take
    assert plan.already_claimed == ()
    row = (
        HandlerFloorFillWorkQueue(
            store=store, now=lambda: now, lease_ttl_seconds=600
        ).row("q-a")
        or {}
    )
    assert row["restarts"] == 1


def test_a_lane_that_crashed_after_its_resend_is_refused_with_the_count(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    now = datetime.now(UTC)
    rows = [
        _claim(now - timedelta(minutes=50)),
        _terminal(now - timedelta(minutes=40), "failed"),
    ]
    plan, store = _plan_after(tmp_path, capsys, rows, restarts=1)
    assert "q-a" not in plan.take
    assert plan.gave_up == ("q-a",)
    row = (
        HandlerFloorFillWorkQueue(
            store=store, now=lambda: now, lease_ttl_seconds=600
        ).row("q-a")
        or {}
    )
    assert row["reason"] == "crashed after 2 sends"


@pytest.mark.parametrize("outcome", ["done", "handed-off", "blocked", "partial"])
def test_a_lane_that_ended_with_a_result_is_never_reopened(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], outcome: str
) -> None:
    now = datetime.now(UTC)
    rows = [
        _claim(now - timedelta(minutes=50)),
        _terminal(now - timedelta(minutes=40), outcome),
    ]
    plan, store = _plan_after(tmp_path, capsys, rows)
    assert "q-a" not in plan.take
    assert plan.gave_up == ()
    assert plan.never_started == ()
    assert _state(store) == "done"


def test_a_claim_after_the_crash_makes_the_lane_claimed_again(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    now = datetime.now(UTC)
    rows = [
        _claim(now - timedelta(minutes=50)),
        _terminal(now - timedelta(minutes=40), "failed"),
        _claim(now - timedelta(minutes=30)),
    ]
    plan, store = _plan_after(tmp_path, capsys, rows)
    assert "q-a" not in plan.take
    assert plan.never_started == ()
    assert _state(store) == "done"


def test_a_terminal_with_no_outcome_text_is_left_alone(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    now = datetime.now(UTC)
    rows = [
        _claim(now - timedelta(minutes=50)),
        _terminal(now - timedelta(minutes=40), "", ""),
    ]
    plan, store = _plan_after(tmp_path, capsys, rows)
    assert "q-a" not in plan.take
    assert plan.never_started == ()
    assert _state(store) == "done"


def test_a_crash_older_than_the_lookback_is_not_judged(tmp_path: Path) -> None:
    cfg = fill.load_queue_config(str(tmp_path))["lane_rows"]
    until = T0 + timedelta(hours=30)
    old = until - timedelta(seconds=BOUNDS.claim_lookback_seconds + 600)
    rows = [_claim(old - timedelta(minutes=10)), _terminal(old, "failed")]
    environ = {cfg["command_env"]: _reader(tmp_path, rows, truncated=False)}
    lanes = fill.lane_rows(cfg, until - timedelta(hours=1), until, environ)
    assert lanes.crashed_after_claim(until, BOUNDS.claim_lookback_seconds) == {}


def test_lane_rows_returns_each_lane_s_newest_claim_terminal_and_crash(
    tmp_path: Path,
) -> None:
    cfg = fill.load_queue_config(str(tmp_path))["lane_rows"]
    until = T0 + timedelta(hours=3)
    rows = [
        _claim(until - timedelta(minutes=50)),
        _terminal(until - timedelta(minutes=40), "failed"),
    ]
    environ = {cfg["command_env"]: _reader(tmp_path, rows, truncated=False)}
    lanes = fill.lane_rows(cfg, until - timedelta(hours=1), until, environ)
    assert lanes.claim_at["q-a"] == until - timedelta(minutes=50)
    assert lanes.terminal_at["q-a"] == until - timedelta(minutes=40)
    assert lanes.crashed == frozenset({"q-a"})


def test_a_crash_from_before_the_last_send_does_not_spend_the_re_send(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    now = datetime.now(UTC)
    rows = [
        _claim(now - timedelta(minutes=80)),
        _terminal(now - timedelta(minutes=70), "failed"),
    ]
    plan, store = _plan_after(tmp_path, capsys, rows, restarts=1)
    assert (plan.take, plan.gave_up) == (("q-b", "q-c", "q-d"), ())
    assert _state(store) == "done"


_EXIT70_OUTPUT = (
    "REMOTE-LANE-PR-HEAD-UNREADABLE watcher state is absent on this host\n"
    "FAILED remote-lane lane=q-a host=host-a status=pr-head-unreadable exit=70 duration_s=1.2\n"
    "NOT-PLACED lane=q-a host=host-a exit=70: the runner did not start the lane; place it again"
)


def test_a_not_placed_exit_70_carries_the_runner_s_own_cause() -> None:
    verdict = judge("b", "-", 70, _EXIT70_OUTPUT, attempts=0, max_attempts=3)
    assert "pr-head-unreadable" in verdict.reason
    assert "REMOTE-LANE-PR-HEAD-UNREADABLE" in verdict.reason
    assert "NOT-PLACED" in verdict.reason
    final = judge("b", "-", 70, _EXIT70_OUTPUT, attempts=2, max_attempts=3)
    assert final.action == "refuse"
    assert "pr-head-unreadable" in final.reason


def test_a_not_placed_exit_70_for_an_unresolved_repo_names_it() -> None:
    output = (
        "cannot resolve OmniNode-ai/omnimarket default branch\n"
        "FAILED remote-lane lane=q-a host=host-a status=repo-unresolved exit=70 duration_s=0.4\n"
        "NOT-PLACED lane=q-a host=host-a exit=70: the runner did not start the lane; place it again"
    )
    assert (
        "repo-unresolved"
        in judge("b", "-", 70, output, attempts=2, max_attempts=3).reason
    )
