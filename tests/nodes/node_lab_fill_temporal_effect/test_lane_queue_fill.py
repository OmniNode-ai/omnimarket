# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lane queue fill (OMN-26962): no line lost, none sent twice, every refusal named or repaired."""

from __future__ import annotations

import io
import json
import re
import sys
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from importlib import resources
from pathlib import Path

import pytest
import yaml

from omnimarket.handlers import operating_limits
from omnimarket.handlers.handler_packaged_contract_loader import (
    load_packaged_contract_section,
)
from omnimarket.nodes.node_floor_fill_orchestrator.handlers.handler_floor_fill_work_queue import (
    LEASE_PREFIX,
    HandlerFloorFillWorkQueue,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.ports import (
    ModelStateRead,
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
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.handler_queue_places import (
    HandlerQueuePlaces,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.placement_verdict import (
    judge,
    repaired,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models import (
    model_lane_queue_limits,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.lab_fill_bounds import (
    schedule_execution_timeout,
)
from omnimarket.nodes.node_lane_fill_tick_effect import runtime_fill_tick
from omnimarket.nodes.node_lane_fill_tick_effect.runtime_pass_memory import (
    ModelPassMemorySettings,
)
from tests.helpers.operating_limits import QUEUE_ROOM_LIMITS, LimitsStore
from tests.nodes.node_lab_fill_temporal_effect.recorded_door_refusals import (
    DECLARED_SITE_OVERLAPS,
    NESTED_TITLES,
    RESENDS,
)
from tests.nodes.node_lane_fill_tick_effect.test_fill_tick_rows_limit_fence_omn19998 import (
    T0 as TICK_TIME,
)
from tests.nodes.node_lane_fill_tick_effect.test_fill_tick_rows_limit_fence_omn19998 import (
    _limits,
    _line,
    _Pass,
)
from tests.nodes.node_lane_fill_tick_effect.test_pass_memory_omn28003 import (
    MIB,
    _cgroup,
)

pytestmark = pytest.mark.unit

T0 = datetime(2026, 12, 14, 20, 0, tzinfo=UTC)
QUEUE = (
    "# a comment line is not a lane\n"
    "q-a\tOMN-1\tomnimarket\tlab\t-\tfix a\\nROUTE: x\\nticket-criteria: OMN-1\\n> AC1: c -- falsifier: f\\nproves: AC1\tsonnet\n"
    "q-b\tOMN-1\tomnimarket\tlab\t-\tsame ticket, later\\nticket-criteria: OMN-1\\n> AC1: c -- falsifier: f\\nproves: AC1\t\n"
    "q-c\tOMN-2\tomnibase_core\tlab\tomnibase_core#7\tcontinue c after omnimarket#9\\nticket-criteria: OMN-2\\n> AC1: c -- falsifier: f\\nproves: AC1\tsonnet\n"
    "\n"
    "q-d\tOMN-3\tomnimarket\tlab\t-\tfix d\\nticket-criteria: OMN-3\\n> AC1: c -- falsifier: f\\nproves: AC1\tsonnet\n"
)


def _fit(ticket: int) -> str:
    """The lines a code brief carries to pass the criteria-fit rule: its ticket quote and the label it proves."""
    return f"\\nticket-criteria: OMN-{ticket}\\n> AC1: c -- falsifier: f\\nproves: AC1"


#: The queue as ``queue-load`` takes it: every brief states when its state was read.
LOADABLE = "".join(
    "\t".join([*c[:5], c[5] + "\\nRead at: 2026-12-14T19:00:00Z", *c[6:]]) + "\n"
    for c in (row.split("\t") for row in QUEUE.splitlines() if row and row[0] != "#")
)
BOUNDS = lane_queue.ModelLaneQueueBounds.model_validate(
    fill.with_store_limits(
        fill.load_queue_config("."),
        {},
        _limits({"max_parallel": 2}, room={**QUEUE_ROOM_LIMITS, "max_attempts": 3}),
    )["bounds"]
)


class _Lab:
    """The shared queue, a clock and the lanes that claimed: what outlives any one worker."""

    def __init__(self, *, queue_text: str = QUEUE, **room: int) -> None:
        self.bounds = BOUNDS
        if room:
            store = _limits({"max_parallel": 1}, room={**QUEUE_ROOM_LIMITS, **room})
            config = fill.with_store_limits(fill.load_queue_config("."), {}, store)
            self.bounds = lane_queue.ModelLaneQueueBounds.model_validate(
                config["bounds"]
            )
        self.now = T0
        self.start_by = T0 + timedelta(days=1)
        self.claimed: set[str] = set()
        self.sent: list[str] = []
        self.store = InMemoryFloorStateStore()
        self.queue = HandlerFloorFillWorkQueue(
            store=self.store,
            now=lambda: self.now,
            lease_ttl_seconds=600,
        )
        self.queue.enqueue_documents(lane_queue.read_lines(queue_text))

    def plan(self, run: str, room: int = 6) -> lane_queue.ModelLaneQueuePlan:
        return lane_queue.plan_tick(
            self.queue,
            placer=run,
            room=room,
            claimed=self.claimed,
            now=self.now,
            bounds=self.bounds,
            places=HandlerQueuePlaces(),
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

        result = lane_queue.launch_tick(
            plan,
            self.queue,
            place or good,
            self.bounds,
            start_by=self.start_by,
            now=lambda: self.now,
        )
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
    # q-b is a second line of q-a's ticket: it waits while run-1 holds q-a (OMN-19998).
    assert lab.plan("run-2", room=6).take == ("q-d",)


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

    result = lane_queue.launch_tick(
        plan, lab.queue, full, serial, start_by=lab.start_by, now=lambda: lab.now
    )
    assert result.placed == 0
    assert calls == ["q-a", "q-c", "q-d"]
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
    cited = [
        text
        for text in lane_queue.task_text(line).splitlines()[1:]
        if text.startswith(("continues-pr=", "cites-pr="))
    ]
    assert cited == [
        "continues-pr=omnibase_core#7",
        "cites-pr=omnimarket#9",
    ]


def test_a_load_names_a_bad_line_and_two_lines_of_one_name() -> None:
    with pytest.raises(lane_queue.LaneQueueError, match="columns"):
        lane_queue.read_lines("q-x\tOMN-1\tomnimarket")
    with pytest.raises(lane_queue.LaneQueueError, match="two different lines"):
        lane_queue.read_lines(
            QUEUE + "q-a\tOMN-9\tomnimarket\tlab\t-\tother\\nkind: analysis\t\n"
        )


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
    source.write_text(LOADABLE, encoding="utf-8")
    root = ["--registry-root", str(tmp_path)]
    hold = ["--held", "--reason", "not yet", "--until", "2099-01-01T00:00:00Z"]
    assert _run(["queue-load", "--file", str(source), *hold, *root], store, {}) == 0
    assert json.loads(capsys.readouterr().out) == {
        "read": 4,
        "added": 4,
        "stored": 4,
        "refused": [],
        "stored_names": ["q-a", "q-b", "q-c", "q-d"],
        "refused_names": [],
        # No PR watcher snapshot, so the continuing line's head is not read and the answer says so (OMN-26961).
        "head_delivers_unread": [
            {
                "lane": "q-c",
                "reason": "the PR watcher snapshot holds no head of omnibase_core#7",
            }
        ],
        # No ticket read command answers here, so no line was checked for doubled labels (OMN-28357).
        "doubled_labels_unread": ["q-a", "q-b", "q-c", "q-d"],
    }
    assert _run(["queue-read", *root], store, {}) == 0
    assert json.loads(capsys.readouterr().out) == {"counts": {"held": 4}}
    step = {fill.ENV_STEP_KEY: "run-1/plan"}
    assert _run(["queue-plan", *root], store, step) == fill.EXIT_INPUT_UNAVAILABLE
    assert "placement-settings" in capsys.readouterr().err


def test_a_load_with_no_umbrella_tickets_anywhere_exits_69(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Env, store and file all missing: the intake cannot read the umbrella set, so the step ends 69 (OMN-26962)."""
    from omnimarket.handlers.node_overlay_reader import NodeOverlayError
    from omnimarket.nodes.node_umbrella_ticket_compute.handlers import (
        handler_umbrella_ticket as umbrella,
    )

    source = tmp_path / "queue.tsv"
    source.write_text(LOADABLE, encoding="utf-8")
    root = ["--registry-root", str(tmp_path)]
    monkeypatch.delenv("ONEX_UMBRELLA_TICKETS")
    with pytest.raises(NodeOverlayError):
        umbrella.umbrella_tickets({})
    store = InMemoryFloorStateStore()
    step = {fill.ENV_STEP_KEY: "run-1/load"}
    assert _run(["queue-load", "--file", str(source), *root], store, step) == (
        fill.EXIT_INPUT_UNAVAILABLE
    )
    assert "umbrella_tickets" in capsys.readouterr().err
    # Positive control: with the variable set the same load succeeds.
    monkeypatch.setenv("ONEX_UMBRELLA_TICKETS", "OMN-17427")
    assert _run(["queue-load", "--file", str(source), *root], store, step) == 0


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
    cfg = fill.with_store_limits(fill.load_queue_config(str(tmp_path)), {})["lane_rows"]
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
    cfg = fill.with_store_limits(fill.load_queue_config(str(tmp_path)), {})["lane_rows"]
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
    queue_file.write_text(LOADABLE, encoding="utf-8")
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
    assert plan.leased == 1


def test_queue_room_from_store_recounts_a_claim_on_the_next_plan(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    store = LimitsStore()
    monkeypatch.setattr(operating_limits, "_process_store", lambda **_: store)
    marker = fill.with_store_limits(fill.load_queue_config(str(tmp_path)), {})[
        "lane_rows"
    ]["remote_lane_cell"]
    claim = _ledger_row(
        "CLAIM", "q-running", datetime.now(UTC) - timedelta(minutes=5), marker
    )
    for life, skew, expected in [(120, 0, 6), (400, 0, 5), (400, 200, 6)]:
        store.records["lane_queue_room_limits"] = {
            **QUEUE_ROOM_LIMITS,
            "running_life_seconds": life,
            "clock_skew_seconds": skew,
        }
        plan, _ = _plan_after(tmp_path, capsys, [claim])
        assert plan.room == expected


@pytest.mark.parametrize("key", QUEUE_ROOM_LIMITS)
def test_queue_room_from_store_requires_each_key_before_leasing(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    key: str,
) -> None:
    store = LimitsStore()
    record = dict(QUEUE_ROOM_LIMITS)
    del record[key]
    store.records["lane_queue_room_limits"] = record
    monkeypatch.setattr(operating_limits, "_process_store", lambda **_: store)
    lab = _Lab()
    lab.queue.put_document(
        fill.SETTINGS_KEY,
        lane_queue.ModelLaneQueueSettings(
            max_running_lanes=2,
            runner="/runner.py",
            place_flags=("--flag",),
            secret_folder="/folder",
            secret_names=(),
        ).model_dump_json(),
    )
    plan_result = _run(
        ["queue-plan", "--registry-root", str(tmp_path)],
        lab.store,
        {fill.ENV_STEP_KEY: "run-1/plan"},
    )
    assert plan_result == fill.EXIT_INPUT_UNAVAILABLE
    assert (
        f"LIMITS_UNREAD: record=lane_queue_room_limits keys={key}:"
        in capsys.readouterr().err
    )
    assert lab.queue.held_by("run-1") == ()


def test_queue_room_from_store_uses_the_record_for_every_bound(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = LimitsStore()
    monkeypatch.setattr(operating_limits, "_process_store", lambda **_: store)
    declared = yaml.safe_load(fill.CONTRACT.read_text())["lane_queue"]
    assert declared["bounds"] == {"pool_host": "lab"}
    assert "running_life_seconds" not in declared["lane_rows"]
    assert "lease_factor" not in load_packaged_contract_section(
        "node_lane_fill_tick_effect", "pass_budget"
    )
    settings = yaml.safe_load(
        resources.files("omnimarket.nodes.node_overlay_setting_set_effect")
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )
    (spec,) = (
        entry
        for entry in settings["settable_settings"]
        if entry["overlay_id"] == declared["room_limits_overlay"]
    )
    assert spec["whole_document"]
    assert spec["first_document"] == {}
    model = model_lane_queue_limits.ModelLaneQueueRoomLimits
    assert spec["document_model"] == f"{model.__module__}:{model.__name__}"
    config = fill.load_queue_config(str(tmp_path))
    for change in (1, 2):
        changed = {key: value + change for key, value in QUEUE_ROOM_LIMITS.items()}
        store.records["lane_queue_room_limits"] = changed
        loaded = fill.with_store_limits(config, {})
        bounds = lane_queue.ModelLaneQueueBounds.model_validate(loaded["bounds"])
        assert bounds.model_dump(include=set(changed)) == changed
        assert (
            loaded["lane_rows"]["running_life_seconds"]
            == changed["running_life_seconds"]
        )


def test_queue_room_from_store_launch_refuses_an_unanswered_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    lab = _Lab()
    plan = lab.plan("run-1", room=1)
    store = LimitsStore()
    store.records["lane_queue_room_limits"] = TimeoutError()
    monkeypatch.setattr(operating_limits, "_process_store", lambda **_: store)
    monkeypatch.setattr(sys, "stdin", io.StringIO(plan.model_dump_json()))
    place_result = _run(
        ["queue-place", "--registry-root", str(tmp_path)], lab.store, {}
    )
    assert place_result == fill.EXIT_INPUT_UNAVAILABLE
    error = capsys.readouterr().err
    assert "LIMITS_UNREAD: record=lane_queue_room_limits" in error
    assert "NodeOverlayStoreUnansweredError" in error
    assert lab.queue.held_by(plan.placer) == plan.take
    assert not (lab.queue.row("q-a") or {}).get("started_at")


@pytest.mark.parametrize(("stops", "percent", "short"), [(1, 33, False), (2, 34, True)])
def test_queue_room_from_store_stops_and_reports_a_shortfall_at_the_stored_thresholds(
    stops: int, percent: int, short: bool
) -> None:
    lab = _Lab(max_stop_answers_in_a_row=stops, shortfall_percent=percent)
    calls: list[str] = []

    def place(line: lane_queue.ModelLaneQueueLine) -> tuple[int, str]:
        calls.append(line.lane)
        return (0, "PLACED") if len(calls) == 1 else (75, "NOT-PLACED exit=75")

    result = lane_queue.launch_tick(
        lab.plan("run-1", room=3),
        lab.queue,
        place,
        lab.bounds,
        start_by=lab.start_by,
        now=lambda: lab.now,
    )
    assert len(calls) == 1 + stops
    assert result.placed == 1
    assert bool(result.shortfall) is short


@pytest.mark.parametrize(("attempts", "expected"), [(1, "refuse"), (2, "release")])
def test_queue_room_from_store_counts_failed_sends(
    attempts: int, expected: str
) -> None:
    lab = _Lab(max_attempts=attempts)
    launch_result = lab.launch(lab.plan("run-1", room=1), lambda _: (70, "NOT-PLACED"))
    assert launch_result == {"q-a": expected}


@pytest.mark.parametrize(("settle", "retaken"), [(700, True), (800, False)])
def test_queue_room_from_store_counts_an_unsettled_start(
    settle: int, retaken: bool
) -> None:
    lab = _Lab(settle_seconds=settle)
    launch_result = lab.launch(lab.plan("run-1", room=1), lambda _: None)
    assert launch_result == {"q-a": "unsettled"}
    lab.now += timedelta(seconds=750)
    plan_result = lab.plan("run-2")
    assert ("q-a" in plan_result.take) is retaken


@pytest.mark.parametrize(
    ("grace", "restarts", "taken", "gave_up"),
    [(601, 0, False, False), (599, 0, False, True), (599, 1, True, False)],
)
def test_queue_room_from_store_observes_claim_grace_and_restart_count(
    grace: int, restarts: int, taken: bool, gave_up: bool
) -> None:
    lab = _Lab(claim_grace_seconds=grace, max_restarts=restarts)
    lab.launch(lab.plan("run-1", room=1), lambda _: (0, "PLACED"))
    lab.now += timedelta(seconds=600)
    plan = lab.plan("run-2")
    assert ("q-a" in plan.take) is taken
    assert ("q-a" in plan.gave_up) is gave_up


@pytest.mark.parametrize(("threshold", "delay"), [(1, 90), (1, 120), (2, 90)])
def test_queue_room_from_store_delays_at_the_host_refusal_count(
    threshold: int, delay: int
) -> None:
    lab = _Lab(
        queue_text=_line("q-a", 1),
        max_host_state_ends=threshold,
        host_state_delay_seconds=delay,
    )
    lab.launch(lab.plan("run-1", room=1), lambda _: (0, "PLACED"))
    lab.now += timedelta(seconds=60)
    plan = lane_queue.plan_tick(
        lab.queue,
        placer="run-2",
        room=1,
        claimed=set(),
        now=lab.now,
        bounds=lab.bounds,
        places=HandlerQueuePlaces(),
        host_state={"q-a": (T0 + timedelta(seconds=10), "host refused")},
    )
    assert ("q-a" in plan.take) is (threshold > 1)
    if threshold == 1:
        lab.now += timedelta(seconds=delay - 1)
        plan_result = lab.plan("run-3")
        assert "q-a" not in plan_result.take
        lab.now += timedelta(seconds=2)
        plan_result = lab.plan("run-4")
        assert "q-a" in plan_result.take


@pytest.mark.parametrize("factor", [1, 2, 3])
def test_queue_room_from_store_tick_reads_back_the_record_and_leases_per_place(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    factor: int,
) -> None:
    """The actual fill command has room for one runner, even with free lane slots."""
    room = {
        **QUEUE_ROOM_LIMITS,
        "claim_lookback_seconds": 8000,
        "clock_skew_seconds": 17,
        "lease_factor": factor,
    }
    reads: list[tuple[datetime, datetime]] = []

    class Pass(_Pass):
        def _read_lanes(
            self, since: datetime, until: datetime, /
        ) -> fill.ModelLaneRows:
            reads.append((since, until))
            return super()._read_lanes(since, until)

    lab = Pass(tmp_path, "".join(_line(f"q-{n}", n) for n in range(1, 5)))
    cgroup = _cgroup(tmp_path / "cgroup", limit=str(1400 * MIB), used_mib=300)
    monkeypatch.setattr(
        runtime_fill_tick,
        "pass_memory_settings",
        lambda _store: ModelPassMemorySettings(
            runner_mib=260, reserve_mib=768, max_runners=40, cgroup_dir=str(cgroup)
        ),
    )
    run_result = lab.run(_limits({"max_parallel": 2}, room=room))
    assert run_result == 0
    until = TICK_TIME + timedelta(seconds=17)
    assert reads == [(until - timedelta(seconds=8000), until)]
    result = lab.kept()
    assert (result["room"], result["leased"], result["placed"]) == (1, factor, 1)
    assert len(lab.sent) == 1
    leased = {f"q-{n}" for n in range(1, factor + 1)}
    assert lab.sent[0] in leased
    for lane in leased - set(lab.sent):
        released = lab.queue.row(lane)
        assert released is not None
        assert (released["reason"], released["attempts"]) == (lane_queue.RUN_FULL, 0)
    stage = capsys.readouterr().err
    assert "placement-start room=1 fit=1" in stage
    assert json.loads(stage.split("lane_queue_room_limits=")[1].split()[0]) == room


@pytest.mark.parametrize(
    "record",
    [
        None,
        {**QUEUE_ROOM_LIMITS, "lease_factor": 0},
        {**QUEUE_ROOM_LIMITS, "lease_factor": True},
    ],
)
def test_queue_room_from_store_tick_refuses_before_leasing(
    tmp_path: Path, record: dict[str, object] | None
) -> None:
    lab = _Pass(tmp_path, _line("q-1", 1))
    run_result = lab.run(_limits({"max_parallel": 1}, room=record))
    assert run_result == 69
    detail = lab.kept()["refusal"]["detail"]
    assert "LIMITS_UNREAD: record=lane_queue_room_limits" in detail
    assert "lease_factor" in detail
    assert lab.sent == []
    assert lab.queue.row("q-1") is None


def test_a_remote_claim_older_than_a_lane_s_life_does_not_hold_room(
    tmp_path: Path,
) -> None:
    """A lane that died before its runner wrote a TERMINAL held room for the whole lookback: 66 counted, 15 ran."""
    cfg = fill.with_store_limits(fill.load_queue_config(str(tmp_path)), {})["lane_rows"]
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
    lookback = fill.with_store_limits(fill.load_queue_config(str(tmp_path)), {})[
        "bounds"
    ]["claim_lookback_seconds"]
    assert life <= timedelta(seconds=int(lookback))


def test_a_placement_runs_in_its_own_scope_and_its_runner_lives_on_the_lanes_host(
    tmp_path: Path,
) -> None:
    """What launches a lane ends before it: the supervisor runs on a lab host, or the start is refused (OMN-26673)."""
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
    assert (answer[0], host_runner) == (0, "required")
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
    cfg = {
        **fill.with_store_limits(fill.load_queue_config(str(tmp_path)), {})[
            "lane_rows"
        ],
        "window_seconds": 3600,
    }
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
    serial = BOUNDS.model_copy(
        update={"max_parallel": 1, "max_stop_answers_in_a_row": 2}
    )
    plan = lab.plan("run-1")
    result = lane_queue.launch_tick(
        plan,
        lab.queue,
        lambda _line: (2, said),
        serial,
        start_by=lab.start_by,
        now=lambda: lab.now,
    )
    assert [p.outcome for p in result.placements] == ["release"] * 3
    assert result.placements[0].reason.startswith("PLACEMENT lane=q-a")
    assert result.placements[2].reason == lane_queue.RUN_STOPPED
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
        plan,
        lab.queue,
        _refusal_of_the_line_s_own_brief(reason),
        serial,
        start_by=lab.start_by,
        now=lambda: lab.now,
    )
    by_lane = {p.lane: p for p in result.placements}
    assert by_lane["q-a"].outcome == "refuse"
    assert by_lane["q-a"].reason.startswith("PLACEMENT lane=q-a")
    assert reason in by_lane["q-a"].reason
    assert by_lane["q-c"].outcome == "placed"
    assert by_lane["q-d"].outcome == "placed"
    assert "q-a" not in lab.plan("run-2").take


def test_a_controller_keeps_out_refusal_settles_the_line_refused_at_once() -> None:
    """The runner's status controller-keeps-out is final: no retry changes the landing controller's answer (OMN-27135)."""
    reason = "REMOTE-LANE-CONTROLLER-KEEPS-OUT lane=q-a excluded_repo#2486: repository excluded_repo is excluded"
    said = f"PLACEMENT lane=q-a status=controller-keeps-out host=none reason={reason}"

    def place(line: lane_queue.ModelLaneQueueLine) -> tuple[int, str]:
        if line.lane == "q-a":
            return 2, said
        return 0, f"PLACED lane={line.lane}"

    verdict = judge("fix a", "-", 2, said, attempts=0, max_attempts=3)
    assert verdict.action == "refuse"
    assert reason in verdict.reason

    lab = _Lab()
    serial = BOUNDS.model_copy(update={"max_parallel": 1})
    result = lane_queue.launch_tick(
        lab.plan("run-1"),
        lab.queue,
        place,
        serial,
        start_by=lab.start_by,
        now=lambda: lab.now,
    )
    by_lane = {p.lane: p for p in result.placements}
    assert by_lane["q-a"].outcome == "refuse"
    assert reason in by_lane["q-a"].reason
    assert by_lane["q-c"].outcome == "placed"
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


def _wide_lab(extra: int) -> _Lab:
    """The four-line queue plus ``extra`` more lines of their own tickets (q-x0 ...), 3 + extra tickets in all."""
    lab = _Lab()
    lab.queue.enqueue_documents(
        lane_queue.read_lines(
            "".join(
                f"q-x{i}\tOMN-{100 + i}\tomnimarket\tlab\t-\tfix {i}{_fit(100 + i)}\tsonnet\n"
                for i in range(extra)
            )
        )
    )
    return lab


def test_a_run_with_room_31_and_six_refused_lines_places_more_than_six() -> None:
    """2026-12-15: every run leased 6 against room 31 and the refused ones kept their slots, 3.2 placed per run."""
    lab = _wide_lab(36)
    refused = {f"q-x{i}" for i in range(6)}
    plan = lab.plan("run-1", room=31)
    assert (plan.room, plan.leased, len(plan.take)) == (31, 31, 31)

    def place(line: lane_queue.ModelLaneQueueLine) -> tuple[int, str]:
        if line.lane in refused:
            return 3, f"REFUSED brief check for {line.lane}"
        return 0, f"PLACED lane={line.lane}"

    launch = lane_queue.launch_tick(
        plan,
        lab.queue,
        place,
        BOUNDS,
        start_by=lab.start_by,
        now=lambda: lab.now,
    )
    assert launch.placed == 25
    assert launch.placed > 6
    assert (launch.room, launch.leased, launch.attempted) == (31, 31, 31)
    assert launch.stopped_by == lane_queue.STOPPED_BY_DONE


def test_a_run_near_its_deadline_starts_no_placement_and_puts_the_rest_back() -> None:
    lab = _wide_lab(10)
    lab.start_by = T0 + timedelta(seconds=250)
    serial = BOUNDS.model_copy(update={"max_parallel": 1})
    plan = lab.plan("run-1", room=8)

    def slow(line: lane_queue.ModelLaneQueueLine) -> tuple[int, str]:
        lab.now += timedelta(seconds=100)
        return 0, f"PLACED lane={line.lane}"

    launch = lane_queue.launch_tick(
        plan, lab.queue, slow, serial, start_by=lab.start_by, now=lambda: lab.now
    )
    # Starts at +0, +100 and +200 s; at +300 s the 250 s limit has passed.
    assert (launch.placed, launch.attempted) == (3, 3)
    assert launch.stopped_by == lane_queue.STOPPED_BY_DEADLINE
    cut = [p for p in launch.placements if p.outcome == "release"]
    assert len(cut) == 5
    assert {p.reason for p in cut} == {lane_queue.RUN_OUT_OF_TIME}
    # A cut-off line spent no attempt and is leased again by the next run.
    assert all((lab.queue.row(p.lane) or {})["attempts"] == 0 for p in cut)
    assert {p.lane for p in cut} <= set(lab.plan("run-2", room=8).take)


def test_the_answers_carry_the_real_room_and_a_run_far_below_it_names_the_shortfall() -> (
    None
):
    lab = _wide_lab(36)
    plan = lab.plan("run-1", room=31)
    refuse_all = lane_queue.launch_tick(
        plan,
        lab.queue,
        lambda _line: (3, "REFUSED brief check"),
        BOUNDS,
        start_by=lab.start_by,
        now=lambda: lab.now,
    )
    assert (refuse_all.room, refuse_all.leased, refuse_all.pending) == (
        31,
        31,
        plan.pending,
    )
    assert refuse_all.placed == 0
    assert refuse_all.shortfall.startswith("placed 0 of 31 possible (room 31, pending")
    assert refuse_all.shortfall.endswith("stopped by done")
    assert json.loads(refuse_all.model_dump_json())["room"] == 31


def test_placement_shortfall_flags_only_a_run_under_the_declared_share() -> None:
    def shortfall(placed: int, room: int, pending: int) -> str:
        return lane_queue.placement_shortfall(
            placed=placed,
            room=room,
            pending=pending,
            percent=25,
            stopped_by="deadline",
        )

    assert shortfall(3, 31, 101)  # the 2026-12-15 reading: 3.2 of 31
    assert not shortfall(9, 31, 101)
    assert not shortfall(0, 0, 101)  # no room, nothing was possible
    assert not shortfall(0, 31, 0)  # nothing waiting
    assert not shortfall(2, 31, 4)  # 4 waiting, 2 placed is half of what was possible


def test_the_deadline_follows_the_run_s_scheduled_start() -> None:
    now = datetime(2026, 12, 15, 21, 10, 49, tzinfo=UTC)
    run = "lane-queue-fill-every-10m-workflow-2026-12-15T21:10:00Z"
    assert lane_queue.run_start(run) == datetime(2026, 12, 15, 21, 10, tzinfo=UTC)
    # The run ends 540 s after its start; a placement of up to 220 s must start by +320 s.
    assert lane_queue.start_until(
        run, now=now, execution_seconds=540, activity_seconds=510, place_seconds=220
    ) == datetime(2026, 12, 15, 21, 15, 20, tzinfo=UTC)
    # A run id with no stamp (a direct run) has only its own step's activity timeout.
    assert lane_queue.run_start("direct-run") is None
    assert lane_queue.start_until(
        "direct-run",
        now=now,
        execution_seconds=540,
        activity_seconds=510,
        place_seconds=220,
    ) == now + timedelta(seconds=290)


def test_the_contract_holds_no_per_run_count_and_the_deadline_leaves_a_placement_its_time(
    tmp_path: Path,
) -> None:
    cfg = fill.load_queue_config(str(tmp_path))
    assert "max_per_tick" not in cfg["bounds"]
    bounds = lane_queue.ModelLaneQueueBounds.model_validate(
        fill.with_store_limits(cfg, {})["bounds"]
    )
    assert bounds.shortfall_percent == 25
    # A placement starting at the cutoff ends before the run does.
    execution = schedule_execution_timeout(timedelta(seconds=cfg["interval_seconds"]))
    assert int(cfg["place_timeout_seconds"]) < execution.total_seconds()
    assert int(cfg["place_timeout_seconds"]) <= int(cfg["activity_timeout_seconds"])


def test_a_line_whose_own_input_file_is_missing_does_not_stop_the_run() -> None:
    """2026-12-15T22:20Z: one line's absent input file read as a host fault and 29 leased lines were not tried."""
    said = (
        "PLACEMENT lane=q-5wsessionenv status=prerequisite-unavailable host=none "
        "reason=REMOTE-LANE-PREREQUISITE-REFUSED REMOTE-LANE-INPUT-MISSING /reports/host-setup-diff.md"
    )
    verdict = judge("brief", "-", 2, said, attempts=0, max_attempts=3)
    assert verdict.action == "refuse"
    assert not verdict.stops_run
    assert "REMOTE-LANE-INPUT-MISSING" in verdict.reason
    # A tool the host itself lacks still stops the run.
    host = judge(
        "brief",
        "-",
        2,
        "PLACEMENT lane=q-a status=prerequisite-unavailable host=none reason=REMOTE-LANE-PREREQUISITE-REFUSED uv",
        attempts=0,
        max_attempts=3,
    )
    assert host.stops_run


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
    extra_env: dict[str, str] | None = None,
    kind: str = "",
) -> tuple[lane_queue.ModelLaneQueuePlan, InMemoryFloorStateStore]:
    """The queue-plan verb over a store whose q-a was placed an hour ago and closed, with ``rows`` as the ledger."""
    cfg = fill.with_store_limits(fill.load_queue_config(str(tmp_path)), {})["lane_rows"]
    store = InMemoryFloorStateStore()
    root = ["--registry-root", str(tmp_path)]
    source = tmp_path / "queue.tsv"
    source.write_text(
        LOADABLE.replace("\\nRead at:", f"\\n{kind}\\nRead at:") if kind else LOADABLE,
        encoding="utf-8",
    )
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
        **(extra_env or {}),
    }
    capsys.readouterr()
    assert _run(["queue-plan", *root], store, environ) == 0
    plan = lane_queue.ModelLaneQueuePlan.model_validate_json(capsys.readouterr().out)
    return plan, store


def _state(store: InMemoryFloorStateStore) -> str:
    return str(_row_of(store, datetime.now(UTC)).get("state"))


def _terminal(at: datetime, outcome: str, text: str = CRASH_TEXT) -> dict[str, str]:
    cells = f"outcome={outcome}" if outcome else "friction=none"
    return _ledger_row("TERMINAL", "q-a", at, cells, text)


def _claim(at: datetime) -> dict[str, str]:
    return _ledger_row("CLAIM", "q-a", at, "ticket=OMN-1")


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
    row = _row_of(store, now)
    assert row["reason"] == "crashed after 2 sends"


@pytest.mark.parametrize(
    ("outcome", "text"),
    [
        ("done", CRASH_TEXT),
        ("handed-off", CRASH_TEXT),
        ("blocked", CRASH_TEXT),
        ("", ""),
        ("failed", "a check failed"),
    ],
)
def test_a_lane_that_ended_with_a_result_or_no_lane_error_is_never_reopened(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], outcome: str, text: str
) -> None:
    now = datetime.now(UTC)
    rows = [
        _claim(now - timedelta(minutes=50)),
        _terminal(now - timedelta(minutes=40), outcome, text),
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


def test_a_crash_older_than_the_lookback_is_not_judged(tmp_path: Path) -> None:
    cfg = fill.with_store_limits(fill.load_queue_config(str(tmp_path)), {})["lane_rows"]
    until = T0 + timedelta(hours=30)
    old = until - timedelta(seconds=BOUNDS.claim_lookback_seconds + 600)
    rows = [_claim(old - timedelta(minutes=10)), _terminal(old, "failed")]
    environ = {cfg["command_env"]: _reader(tmp_path, rows, truncated=False)}
    lanes = fill.lane_rows(cfg, until - timedelta(hours=1), until, environ)
    assert lanes.crashed_after_claim(until, BOUNDS.claim_lookback_seconds) == {}


def test_lane_rows_returns_each_lane_s_newest_claim_terminal_and_crash(
    tmp_path: Path,
) -> None:
    cfg = fill.with_store_limits(fill.load_queue_config(str(tmp_path)), {})["lane_rows"]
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


_EXIT70_HEAD = "REMOTE-LANE-PR-HEAD-UNREADABLE watcher state is absent on this host"


def _not_placed(status: str, head: str) -> str:
    return (
        f"{head}\nFAILED remote-lane lane=q-a host=host-a status={status} exit=70 duration_s=1.2\n"
        "NOT-PLACED lane=q-a host=host-a exit=70: the runner did not start the lane; place it again"
    )


def test_a_not_placed_exit_70_carries_the_runner_s_own_cause() -> None:
    output = _not_placed("pr-head-unreadable", _EXIT70_HEAD)
    verdict = judge("b", "-", 70, output, attempts=0, max_attempts=3)
    for word in ("pr-head-unreadable", "REMOTE-LANE-PR-HEAD-UNREADABLE", "NOT-PLACED"):
        assert word in verdict.reason
    final = judge("b", "-", 70, output, attempts=2, max_attempts=3)
    assert final.action == "refuse"
    assert "pr-head-unreadable" in final.reason


def test_a_not_placed_exit_70_for_an_unresolved_repo_names_it() -> None:
    output = _not_placed(
        "repo-unresolved", "cannot resolve OmniNode-ai/omnimarket default branch"
    )
    assert (
        "repo-unresolved"
        in judge("b", "-", 70, output, attempts=2, max_attempts=3).reason
    )


LANE_ERROR_TEXT = (
    "remote lane on h1 ended status=lane-error engine_rc=1; receipt r.json"
)


def _row_of(store: InMemoryFloorStateStore, now: datetime) -> dict[str, object]:
    queue = HandlerFloorFillWorkQueue(
        store=store, now=lambda: now, lease_ttl_seconds=600
    )
    return dict(queue.row("q-a") or {})


def _document_of(store: InMemoryFloorStateStore) -> lane_queue.ModelLaneQueueLine:
    queue = HandlerFloorFillWorkQueue(
        store=store, now=lambda: datetime.now(UTC), lease_ttl_seconds=600
    )
    return lane_queue.parse_line(queue.document("q-a") or "")


@pytest.mark.parametrize(
    ("outcome", "text"),
    [
        ("failed", CRASH_TEXT),
        ("partial", ""),
        ("needs-pr-open", ""),
        ("failed", LANE_ERROR_TEXT),
    ],
)
def test_a_lane_that_ended_unfinished_is_sent_again_once(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], outcome: str, text: str
) -> None:
    now = datetime.now(UTC)
    rows = [
        _claim(now - timedelta(minutes=50)),
        _terminal(now - timedelta(minutes=40), outcome, text),
    ]
    plan, store = _plan_after(tmp_path, capsys, rows)
    assert "q-a" in plan.take
    assert plan.already_claimed == ()
    row = _row_of(store, now)
    assert row["restarts"] == 1
    assert plan.never_started == ("q-a",)


def test_a_lane_that_ended_partial_after_its_resend_is_refused_and_one_status_row_is_written(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    now = datetime.now(UTC)
    rows = [
        _claim(now - timedelta(minutes=50)),
        _terminal(now - timedelta(minutes=40), "partial", ""),
    ]
    written, env = _status_writer(tmp_path)
    plan, store = _plan_after(tmp_path, capsys, rows, restarts=1, extra_env=env)
    assert "q-a" not in plan.take
    assert plan.gave_up == ("q-a",)
    assert _row_of(store, now)["reason"] == "ended-partial after 2 sends"
    # The plan appends nothing itself: the launch step appends its rows after the placements (OMN-19998).
    assert not written.exists()
    lines = plan.status_rows
    assert len(lines) == 1
    for cell in (
        "| STATUS |",
        "lane=q-a",
        "state=queue-ended",
        "ticket=OMN-1",
        "outcome=partial",
    ):
        assert cell in lines[0]


def _status_writer(tmp_path: Path) -> tuple[Path, dict[str, str]]:
    written = tmp_path / "status-rows.txt"
    writer = tmp_path / "writer.py"
    writer.write_text(
        "import sys\n"
        f"open({str(written)!r}, 'a').write(sys.stdin.read())\n"
        'print(\'{"status": "accepted", "message": "ok"}\')\n',
        encoding="utf-8",
    )
    return written, {"ONEX_LEDGER_BUS_APPEND_COMMAND": f"{sys.executable} {writer}"}


def test_the_launch_step_appends_the_plan_s_rows_once(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    written, env = _status_writer(tmp_path)
    store = InMemoryFloorStateStore()
    HandlerFloorFillWorkQueue(
        store=store, now=lambda: T0, lease_ttl_seconds=600
    ).put_document(
        fill.SETTINGS_KEY,
        lane_queue.ModelLaneQueueSettings(
            max_running_lanes=4,
            runner="/opt/runner.py",
            place_flags=("--flag",),
            secret_folder="/folder",
            secret_names=(),
        ).model_dump_json(),
    )
    rows = tuple(
        lane_queue.refusal_status_row(lane, "OMN-1", "no", T0)
        for lane in ("q-a", "q-b")
    )
    plan = lane_queue.ModelLaneQueuePlan(
        placer="run-1", take=(), room=0, leased=0, pending=0, status_rows=rows
    )
    monkeypatch.setattr("sys.stdin", io.StringIO(plan.model_dump_json()))
    code = _run(["queue-place", "--registry-root", str(tmp_path)], store, env)
    assert code == 0, capsys.readouterr().err
    appended = written.read_text(encoding="utf-8").splitlines()
    assert [row.rsplit(" | req=", 1)[0] for row in appended] == list(rows)


def _partial_with_kind(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], kind: str
) -> tuple[lane_queue.ModelLaneQueuePlan, InMemoryFloorStateStore, list[str]]:
    """The plan after a ``kind`` line's lane ended partial, and the STATUS rows the fill wrote."""
    now = datetime.now(UTC)
    rows = [
        _claim(now - timedelta(minutes=50)),
        _terminal(now - timedelta(minutes=40), "partial", ""),
    ]
    written, env = _status_writer(tmp_path)
    plan, store = _plan_after(tmp_path, capsys, rows, extra_env=env, kind=kind)
    assert not written.exists()
    return plan, store, list(plan.status_rows)


def test_fill_uses_controller_admission_analysis_partial_is_final(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    plan, store, lines = _partial_with_kind(tmp_path, capsys, "kind: analysis")
    assert "q-a" not in plan.take
    assert plan.never_started == plan.gave_up == ()
    assert _state(store) == "done"
    assert len(lines) == 1
    assert "state=queue-ended" in lines[0]
    assert "outcome=partial" in lines[0]


def test_fill_uses_controller_admission_fix_partial_still_reopens(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    plan, _, lines = _partial_with_kind(tmp_path, capsys, "kind: fix")
    assert plan.never_started == ("q-a",)
    assert lines == []


def test_the_resent_brief_carries_the_ended_row_and_continues_its_pull_request(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    now = datetime.now(UTC)
    cells = (
        "outcome=partial | blocker=red check on the head | pr=omnimarket#9 | "
        "repo=omnimarket | branch=omn-1-fix | body=left the test unwritten"
    )
    rows = [
        _claim(now - timedelta(minutes=50)),
        _ledger_row("TERMINAL", "q-a", now - timedelta(minutes=40), cells),
    ]
    _, store = _plan_after(tmp_path, capsys, rows)
    line = _document_of(store)
    assert line.pr == "omnimarket#9"
    for part in (
        "red check on the head",
        "omn-1-fix",
        "left the test unwritten",
        "do not redo",
    ):
        assert part in line.brief
    assert line.brief.startswith("fix a\nROUTE: x")
    assert "continues-pr=omnimarket#9" in lane_queue.task_text(line)


def test_a_resent_brief_with_no_named_cells_carries_the_row_text(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    now = datetime.now(UTC)
    rows = [
        _claim(now - timedelta(minutes=50)),
        _terminal(now - timedelta(minutes=40), "needs-pr-open", "pushed no PR yet"),
    ]
    _, store = _plan_after(tmp_path, capsys, rows)
    line = _document_of(store)
    assert "pushed no PR yet" in line.brief
    assert line.pr == "-"


# The plan's ledger read, from the recorded 2026-12-16 run (OMN-24927): each bus read took 11 to 120 s whatever its
# window, the lookback was three reads at once on every run, and the reader answered them one after the other, so the
# plan ran 187 to 272 s against a 320 s start deadline and the 60 s retry read all three again.
def _counting_reader(tmp_path: Path, fail_hour: str = "") -> tuple[str, Path]:
    log = tmp_path / "calls.log"
    reader = tmp_path / "counting.py"
    reader.write_text(
        "import json, sys\n"
        "q = json.load(sys.stdin)\n"
        f"open({str(log)!r}, 'a').write(q['since'] + '\\n')\n"
        f"if {fail_hour!r} and q['since'][11:13] == {fail_hour!r}:\n"
        "    sys.exit('Error: Work-ledger read refused (TimeoutError)')\n"
        "lane = 'l' + q['since'][11:13]\n"
        "row = {'row_type': 'CLAIM', 'row_lane': lane, 'row_timestamp': q['since'],\n"
        "       'raw_row': q['since'] + ' | CLAIM | lane=' + lane + ' | actor=script:onex-remote-lane'}\n"
        "print(json.dumps({'status': 'ok', 'truncated': False, 'rows': [row]}))\n"
    )
    return f"{sys.executable} {reader}", log


def _calls(log: Path) -> list[str]:
    return log.read_text().split() if log.exists() else []


def _queue_cache() -> HandlerFloorFillWorkQueue:
    return HandlerFloorFillWorkQueue(
        store=InMemoryFloorStateStore(), now=lambda: T0, lease_ttl_seconds=600
    )


def test_a_closed_hour_is_read_once_and_the_next_plan_reads_only_the_open_hour(
    tmp_path: Path,
) -> None:
    cfg = {
        **fill.with_store_limits(fill.load_queue_config(str(tmp_path)), {})[
            "lane_rows"
        ],
        "window_seconds": 3600,
    }
    command, log = _counting_reader(tmp_path)
    environ = {cfg["command_env"]: command}
    cache = _queue_cache()
    until = T0 + timedelta(hours=3, minutes=20)
    first = fill.lane_rows(cfg, T0, until, environ, cache=cache)
    assert len(_calls(log)) == 4
    log.unlink()
    second = fill.lane_rows(cfg, T0, until + timedelta(minutes=5), environ, cache=cache)
    assert _calls(log) == ["2026-12-14T23:00:00Z"]
    assert second.claimed == first.claimed == {"l20", "l21", "l22", "l23"}
    assert second.running == first.running


def test_the_hours_that_were_read_stay_stored_when_one_hour_is_refused(
    tmp_path: Path,
) -> None:
    cfg = {
        **fill.with_store_limits(fill.load_queue_config(str(tmp_path)), {})[
            "lane_rows"
        ],
        "window_seconds": 3600,
    }
    command, _ = _counting_reader(tmp_path, fail_hour="22")
    environ = {cfg["command_env"]: command}
    cache = _queue_cache()
    until = T0 + timedelta(hours=3, minutes=20)
    with pytest.raises(fill.LaneQueueInputError, match="TimeoutError"):
        fill.lane_rows(cfg, T0, until, environ, cache=cache)
    healthy, log2 = _counting_reader(tmp_path)
    log2.unlink()
    lanes = fill.lane_rows(cfg, T0, until, {cfg["command_env"]: healthy}, cache=cache)
    assert sorted(_calls(log2)) == ["2026-12-14T22:00:00Z", "2026-12-14T23:00:00Z"]
    assert lanes.claimed == {"l20", "l21", "l22", "l23"}


def test_the_queue_plan_run_again_reads_fewer_windows_than_the_first(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cfg = fill.with_store_limits(fill.load_queue_config(str(tmp_path)), {})["lane_rows"]
    command, log = _counting_reader(tmp_path)
    store = InMemoryFloorStateStore()
    root = ["--registry-root", str(tmp_path)]
    source = tmp_path / "queue.tsv"
    source.write_text(LOADABLE, encoding="utf-8")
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
    environ = {cfg["command_env"]: command, fill.ENV_STEP_KEY: "run-1/plan"}
    assert _run(["queue-plan", *root], store, environ) == 0
    cold = len(_calls(log))
    log.unlink()
    environ[fill.ENV_STEP_KEY] = "run-2/plan"
    assert _run(["queue-plan", *root], store, environ) == 0
    warm = len(_calls(log))
    capsys.readouterr()
    assert warm <= 3 < cold
    assert cold >= 18


def test_a_cold_plan_never_has_more_bus_reads_in_flight_than_the_contract_allows(
    tmp_path: Path,
) -> None:
    cfg = fill.with_store_limits(fill.load_queue_config(str(tmp_path)), {})["lane_rows"]
    log = tmp_path / "flight.log"
    reader = tmp_path / "flight.py"
    reader.write_text(
        "import json, sys, time\n"
        "q = json.load(sys.stdin)\n"
        f"open({str(log)!r}, 'a').write('+\\n')\n"
        "time.sleep(0.4)\n"
        f"open({str(log)!r}, 'a').write('-\\n')\n"
        "print(json.dumps({'status': 'ok', 'truncated': False, 'rows': []}))\n"
    )
    until = T0 + timedelta(hours=3)
    fill.lane_rows(cfg, T0, until, {cfg["command_env"]: f"{sys.executable} {reader}"})
    flying = peak = 0
    for mark in log.read_text().split():
        flying += 1 if mark == "+" else -1
        peak = max(peak, flying)
    assert peak <= int(cfg["max_parallel_reads"])
    assert len(log.read_text().split()) == 2 * 3 * 3600 // int(cfg["window_seconds"])


class _CountingStore(InMemoryFloorStateStore):
    """Counts the loads of each lease key: the live store answers one key at a time, about 30 ms each."""

    def __init__(self) -> None:
        super().__init__()
        self.loads: dict[str, int] = {}

    def load(self, key: str) -> ModelStateRead:
        self.loads[key] = self.loads.get(key, 0) + 1
        return super().load(key)


def test_the_plan_reads_each_queued_key_once_not_once_per_question() -> None:
    """2026-12-16 on the lab fill host: 722 keys took 24 s a sweep and the plan swept four times, about 88 s of the plan."""
    store = _CountingStore()
    queue = HandlerFloorFillWorkQueue(
        store=store, now=lambda: T0, lease_ttl_seconds=600
    )
    lines = "".join(
        f"q-{n}\tOMN-{n}\tomnimarket\tlab\t-\tfix {n}{_fit(n)}\tsonnet\n"
        for n in range(40)
    )
    queue.enqueue_documents(lane_queue.read_lines(lines))
    store.loads.clear()
    plan = lane_queue.plan_tick(
        queue,
        placer="run-1",
        room=5,
        claimed=set(),
        now=T0,
        bounds=BOUNDS,
        places=HandlerQueuePlaces(),
    )
    assert plan.leased == 5
    assert plan.pending == 40
    sweeps = max(store.loads.get(f"{LEASE_PREFIX}q-{n}", 0) for n in range(40))
    assert sweeps <= 2


def test_a_crash_read_from_a_kept_hour_keeps_its_reason_and_its_note(
    tmp_path: Path,
) -> None:
    cfg = {
        **fill.with_store_limits(fill.load_queue_config(str(tmp_path)), {})[
            "lane_rows"
        ],
        "window_seconds": 3600,
    }
    reader = tmp_path / "ended.py"
    reader.write_text(
        "import json, sys\n"
        "q = json.load(sys.stdin)\n"
        "stamp = q['since'][:11] + '20:10:00Z'\n"
        "rows = []\n"
        "if q['since'][11:13] == '20':\n"
        "    rows = [{'row_type': 'TERMINAL', 'row_lane': 'lx', 'row_timestamp': stamp,\n"
        "             'raw_row': stamp + ' | TERMINAL | lane=lx | outcome=needs-pr-open | blocker=pushed no PR yet'}]\n"
        "print(json.dumps({'status': 'ok', 'truncated': False, 'rows': rows}))\n"
    )
    environ = {cfg["command_env"]: f"{sys.executable} {reader}"}
    cache = _queue_cache()
    until = T0 + timedelta(hours=3, minutes=20)
    first = fill.lane_rows(cfg, T0, until, environ, cache=cache)
    second = fill.lane_rows(cfg, T0, until + timedelta(minutes=5), environ, cache=cache)
    assert first.why == second.why == {"lx": "ended-needs-pr-open"}
    assert second.notes["lx"] == {"blocker": "pushed no PR yet"}


def test_a_reopened_line_that_no_longer_passes_intake_is_refused_and_does_not_stop_the_plan() -> (
    None
):
    """2026-12-16 23:40Z on the lab fill host: a line stored before the intake rules, reopened by its lane's end, raised in
    the plan and every attempt of the run exited 65, so the run leased nothing."""
    ledger_brief = "read NOT RUNNING at layer 0 in the integration ledger and fix it"
    queue = HandlerFloorFillWorkQueue(
        store=InMemoryFloorStateStore(),
        now=lambda: T0 - timedelta(hours=1),
        lease_ttl_seconds=600,
    )
    # Stored before the intake rules existed, so the loader's own refusal is not in the way.
    queue.enqueue_documents(
        {
            "q-old": f"q-old\tOMN-1\tomnimarket\tlab\t-\t{ledger_brief}\tsonnet\n",
            "q-ok": "q-ok\tOMN-2\tomnimarket\tlab\t-\tfix b\\nkind: analysis\tsonnet\n",
        }
    )
    assert queue.lease("q-old", "run-0")
    assert queue.complete("q-old", "run-0")
    plan = lane_queue.plan_tick(
        HandlerFloorFillWorkQueue(
            store=queue._store,
            now=lambda: T0,
            lease_ttl_seconds=600,
        ),
        placer="run-1",
        room=5,
        claimed=set(),
        now=T0,
        bounds=BOUNDS,
        crashed={"q-old": T0 - timedelta(minutes=5)},
        why={"q-old": "ended-partial"},
        notes={"q-old": {"blocker": "red check"}},
        places=HandlerQueuePlaces(),
    )
    assert plan.take == ("q-ok",)
    assert plan.malformed == ("q-old",)


def test_a_slot_is_kept_the_moment_it_is_read_not_when_the_whole_lookback_is(
    tmp_path: Path,
) -> None:
    """2026-12-17 00:00Z on the lab fill host: a cold plan ran past its start deadline and was killed, so none of the slots it
    had read were kept and the next run was cold again."""
    cfg = {
        **fill.with_store_limits(fill.load_queue_config(str(tmp_path)), {})[
            "lane_rows"
        ],
        "window_seconds": 3600,
    }
    log = tmp_path / "order.log"
    reader = tmp_path / "slow_last.py"
    reader.write_text(
        "import json, sys, time\n"
        "q = json.load(sys.stdin)\n"
        "last = q['since'][11:13] == '23'\n"
        "if last:\n"
        "    time.sleep(1.5)\n"
        f"open({str(log)!r}, 'a').write('read ' + q['since'][11:13] + '\\n')\n"
        "print(json.dumps({'status': 'ok', 'truncated': False, 'rows': []}))\n"
    )

    class _LoggingCache(HandlerFloorFillWorkQueue):
        def put_document(self, item: str, text: str) -> None:
            with log.open("a") as out:
                out.write(f"put {item[-9:-7]}\n")
            super().put_document(item, text)

    cache = _LoggingCache(
        store=InMemoryFloorStateStore(), now=lambda: T0, lease_ttl_seconds=600
    )
    until = T0 + timedelta(hours=3, minutes=20)
    fill.lane_rows(
        cfg, T0, until, {cfg["command_env"]: f"{sys.executable} {reader}"}, cache=cache
    )
    order = log.read_text().split("\n")
    assert order.index("put 20") < order.index("read 23")


def test_site_overlap_is_cited() -> None:
    output = (
        "REFUSED open pull request omnibase_core#2587 "
        "(fix (a (b)) thing) already changes this brief's declared site src/x.py "
        "and the brief names it in no cell: add continues-pr=... or cites-pr=..."
    )
    verdict = judge("fix a", "-", 3, output, attempts=0, max_attempts=3)
    assert verdict.action == "release"
    assert verdict.brief == "fix a\ncites-pr=omnibase_core#2587"
    again = judge(verdict.brief, verdict.pr, 3, output, attempts=1, max_attempts=3)
    assert again.action == "refuse"


def test_site_overlap_is_cited_on_the_last_attempt() -> None:
    refusal = (
        "REFUSED open pull request omnimarket#{n} (ci: (a (b))) already changes this "
        "brief's declared site .github/workflows/ci.yml and the brief names it in no "
        "cell: add continues-pr=... or cites-pr=..."
    )
    first = judge("fix a", "-", 3, refusal.format(n=1), attempts=2, max_attempts=3)
    assert first.action == "release"
    assert first.brief == "fix a\ncites-pr=omnimarket#1"
    # The repair spends no attempt, so the next open pull request on the site is cited too.
    assert first.counted is False
    second = judge(
        first.brief, first.pr, 3, refusal.format(n=2), attempts=2, max_attempts=3
    )
    assert second.action == "release"
    assert second.brief == "fix a\ncites-pr=omnimarket#1\ncites-pr=omnimarket#2"
    again = judge(
        second.brief, second.pr, 3, refusal.format(n=2), attempts=2, max_attempts=3
    )
    assert again.action == "refuse"


def test_site_and_ticket_continues() -> None:
    output = (
        "REFUSED open pull request omnimarket#8 (draft) already changes this brief's "
        "declared site src/x.py and the brief names it in no cell: add continues-pr=... "
        "or cites-pr=... "
        "REFUSED open pull request omnimarket#8 (draft) already covers this change by ticket OMN-1"
    )
    verdict = judge("fix a", "-", 3, output, attempts=0, max_attempts=3)
    assert verdict.action == "release"
    assert verdict.brief == "fix a\ncontinues-pr=omnimarket#8"
    assert "cites-pr=omnimarket#8" not in verdict.brief
    assert verdict.pr == "omnimarket#8"


def test_draft_site_overlap_is_cited() -> None:
    output = (
        "REFUSED open draft pull request omnimarket#8611 (feat: collect (a (b)) records) "
        "already changes this brief's declared site src/x.py "
        "and the brief names it in no cell: add continues-pr=... or cites-pr=..."
    )
    verdict = judge("fix a", "-", 3, output, attempts=0, max_attempts=3)
    assert verdict.action == "release"
    assert verdict.brief == "fix a\ncites-pr=omnimarket#8611"
    again = judge(verdict.brief, verdict.pr, 3, output, attempts=1, max_attempts=3)
    assert again.action == "refuse"


def test_draft_site_and_ticket_continues() -> None:
    output = (
        "REFUSED open draft pull request omnimarket#8 (wip) already changes this brief's "
        "declared site src/x.py and the brief names it in no cell: add continues-pr=... "
        "or cites-pr=... "
        "REFUSED an open draft pull request omnimarket#8 (wip) already covers this change by ticket OMN-1"
    )
    verdict = judge("fix a", "-", 3, output, attempts=0, max_attempts=3)
    assert verdict.action == "release"
    assert verdict.brief == "fix a\ncontinues-pr=omnimarket#8"
    assert verdict.pr == "omnimarket#8"


_RESEND_OUTPUT = (
    "REFUSED-RESEND OMN-27900: newest TERMINAL of q-5wgatereads-0130c is blocked "
    "(not a repo bar) 87m ago: pr-handoff replays the hosted gate; answer that blocker "
    "and add addresses-block=q-5wgatereads-0130c to the brief"
)


def test_resend_is_repaired() -> None:
    verdict = judge("fix a", "-", 3, _RESEND_OUTPUT, attempts=0, max_attempts=3)
    assert verdict.action == "release"
    assert "\naddresses-block=q-5wgatereads-0130c" in verdict.brief
    assert (
        "\nFirst step: the newest TERMINAL of q-5wgatereads-0130c ended blocked: "
        "pr-handoff replays the hosted gate. Remove that blocker before anything else."
    ) in verdict.brief


def test_resend_bar_and_second_refusal_refuse() -> None:
    bar = (
        "REFUSED-RESEND OMN-27900: newest TERMINAL of q-5wgatereads-0130c is blocked on host "
        "host-x: no disk; change repo or host before sending again"
    )
    assert judge("fix a", "-", 3, bar, attempts=0, max_attempts=3).action == "refuse"
    brief = "fix a\naddresses-block=q-5wgatereads-0130c"
    again = judge(brief, "-", 3, _RESEND_OUTPUT, attempts=1, max_attempts=3)
    assert again.action == "refuse"
    assert again.brief == brief


def test_covered_title_with_nested_parentheses() -> None:
    output = (
        "REFUSED an open pull request omnibase_infra#6786 (OMN-27896: lane resolve no longer "
        "imports the node framework (store read 2.9-4.6 s to 0.5-1.8 s)) already covers this "
        "change by ticket OMN-27896: extend that pull request"
    )
    verdict = judge("fix a", "-", 3, output, attempts=0, max_attempts=3)
    assert verdict.action == "release"
    assert verdict.brief == "fix a\ncontinues-pr=omnibase_infra#6786"
    assert verdict.pr == "omnibase_infra#6786"


def test_every_named_cell_is_supplied() -> None:
    sample = (*DECLARED_SITE_OVERLAPS, *RESENDS, *NESTED_TITLES)
    assert len(sample) == 22
    for line in sample:
        cells = re.findall(r"\b(?:add|or) ([a-z]+(?:-[a-z]+)*)=", line)
        assert cells, line
        brief, _pr = repaired("fix a", "-", line)
        assert any(f"\n{cell}=" in brief for cell in cells), line


def test_lane_rows_names_the_tickets_of_claims_with_no_terminal_after_them(
    tmp_path: Path,
) -> None:
    """OMN-28003 AC5: the floor step derives no line for a ticket a live CLAIM names."""
    cfg = fill.with_store_limits(fill.load_queue_config(str(tmp_path)), {})["lane_rows"]
    until = T0 + timedelta(hours=3)
    at = until - timedelta(minutes=50)
    rows = [
        _ledger_row("CLAIM", "live", at, "ticket=OMN-1"),
        _ledger_row("CLAIM", "two", at, "tickets=OMN-2,OMN-3"),
        _ledger_row("CLAIM", "ended", at, "ticket=OMN-4"),
        _ledger_row("TERMINAL", "ended", at + timedelta(minutes=5), "outcome=done"),
    ]
    environ = {cfg["command_env"]: _reader(tmp_path, rows, truncated=False)}
    lanes = fill.lane_rows(cfg, until - timedelta(hours=1), until, environ)
    assert lanes.claimed_tickets == frozenset({"OMN-1", "OMN-2", "OMN-3"})
