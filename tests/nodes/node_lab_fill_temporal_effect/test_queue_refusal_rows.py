# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Tests for refusal status rows and queue-load refusal reporting."""

from __future__ import annotations

import argparse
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
    runtime_lane_queue_fill as fill,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers import lane_queue
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.handler_queue_places import (
    HandlerQueuePlaces,
)
from tests.nodes.node_lab_fill_temporal_effect.complete_reading import plan_tick
from tests.nodes.node_lab_fill_temporal_effect.failed_start_reading import (
    every_start_failed,
)

pytestmark = pytest.mark.unit

T0 = datetime(2026, 12, 14, 20, 0, tzinfo=UTC)

QUEUE = (
    "q-a\tOMN-1\tomnimarket\tlab\t-\tfix a\\nROUTE: x\\nticket-criteria: OMN-1\\n> AC1: c -- falsifier: f\\nproves: AC1\tsonnet\n"
    "q-b\tOMN-2\tomnibase_core\tlab\tomnibase_core#7\tcontinue b\\nticket-criteria: OMN-2\\n> AC1: c -- falsifier: f\\nproves: AC1\tsonnet\n"
)

BOUNDS = lane_queue.ModelLaneQueueBounds(
    shortfall_percent=25,
    max_parallel=2,
    max_attempts=3,
    max_stop_answers_in_a_row=3,
    pool_host="lab",
    settle_seconds=900,
    claim_grace_seconds=900,
    claim_lookback_seconds=10800,
    max_restarts=1,
)


class _Lab:
    """The shared queue, a clock and the lanes that claimed: what outlives any one worker."""

    def __init__(self) -> None:
        self.now = T0
        self.start_by = T0 + timedelta(days=1)
        self.claimed: set[str] = set()
        self.sent: list[str] = []
        self.queue = HandlerFloorFillWorkQueue(
            store=InMemoryFloorStateStore(),
            now=lambda: self.now,
            lease_ttl_seconds=600,
        )
        self.queue.enqueue_documents(lane_queue.read_lines(QUEUE))

    def plan(self, run: str, room: int = 6) -> lane_queue.ModelLaneQueuePlan:
        return plan_tick(
            self.queue,
            placer=run,
            room=room,
            claimed=self.claimed,
            now=self.now,
            bounds=BOUNDS,
            places=HandlerQueuePlaces(),
        )

    def launch(
        self,
        plan: lane_queue.ModelLaneQueuePlan,
        place: Callable[[lane_queue.ModelLaneQueueLine], tuple[int, str] | None]
        | None = None,
        on_refused: Callable[[str, str, str], None] | None = None,
    ) -> dict[str, str]:
        def good(line: lane_queue.ModelLaneQueueLine) -> tuple[int, str]:
            self.sent.append(line.lane)
            self.claimed.add(line.lane)
            return 0, f"PLACED lane={line.lane}"

        result = lane_queue.launch_tick(
            plan,
            self.queue,
            place or good,
            BOUNDS,
            start_by=self.start_by,
            now=lambda: self.now,
            on_refused=on_refused,
        )
        return {p.lane: p.outcome for p in result.placements}


def _run(
    argv: list[str], store: InMemoryFloorStateStore, environ: dict[str, str]
) -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="verb", required=True)
    for verb in fill.VERBS:
        fill.add_arguments(sub.add_parser(verb), verb)
    return fill.run_verb(parser.parse_args(argv), store=store, environ=environ)


def test_a_placement_judged_refuse_appends_exactly_one_status_row_naming_lane_ticket_and_reason() -> (
    None
):
    lab = _Lab()
    plan = lab.plan("run-1", room=1)
    reason = "REFUSED MAC-BOUND the task has a step that runs on this Mac"
    collected: list[tuple[str, str, str]] = []

    lab.launch(
        plan,
        place=lambda _line: (3, reason),
        on_refused=lambda lane, ticket, r: collected.append((lane, ticket, r)),
    )

    assert collected == [("q-a", "OMN-1", reason)]

    row = lane_queue.refusal_status_row("q-a", "OMN-1", reason, T0)
    assert row == (
        "2026-12-14T20:00:00Z | STATUS | lane=q-a | state=queue-refused"
        " | ticket=OMN-1 | reason=REFUSED MAC-BOUND the task has a step"
        " that runs on this Mac"
    )

    long_reason = "X" * 400
    long_row = lane_queue.refusal_status_row("q-a", "OMN-1", long_reason, T0)
    assert long_row.endswith("| reason=" + "X" * 300)
    assert "X" * 301 not in long_row


def test_a_load_of_an_umbrella_line_and_a_child_line_stores_the_child_and_exits_65_naming_the_umbrella(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    umbrella_line = "q-umb\tOMN-17427\tomnimarket\tlab\t-\tfix the readers of the lane queue\\nticket-criteria: OMN-17427\\n> AC1: c -- falsifier: f\\nproves: AC1\tsonnet"
    child_line = "q-kid\tOMN-27001\tomnimarket\tlab\t-\tfix a child ticket\\nRead at: 2026-12-16T03:00:00Z\\nticket-criteria: OMN-27001\\n> AC1: c -- falsifier: f\\nproves: AC1\tsonnet"
    queue_file = tmp_path / "queue.tsv"
    queue_file.write_text(umbrella_line + "\n" + child_line + "\n", encoding="utf-8")

    store = InMemoryFloorStateStore()
    code = _run(
        ["queue-load", "--file", str(queue_file), "--registry-root", str(tmp_path)],
        store,
        {},
    )

    assert code == 65
    queue = HandlerFloorFillWorkQueue(
        store=store, now=lambda: T0, lease_ttl_seconds=600
    )
    assert queue.document("q-kid") is not None
    assert queue.document("q-umb") is None
    answer = json.loads(capsys.readouterr().out)
    assert (answer["read"], answer["stored"]) == (1, 1)
    assert [(r["lane"], r["ticket"]) for r in answer["refused"]] == [
        ("q-umb", "OMN-17427")
    ]
    assert "umbrella ticket OMN-17427" in answer["refused"][0]["reason"]


def test_a_refused_load_line_reaches_the_append_command_as_one_status_row(
    tmp_path: Path,
) -> None:
    """The step environment's append command takes the row on stdin: one row per refused line, none for a stored one."""
    taken = tmp_path / "rows.txt"
    command = tmp_path / "append.py"
    command.write_text(
        "import sys\n"
        f"open({str(taken)!r}, 'a').write(sys.stdin.read())\n"
        'print(\'{"status": "accepted", "message": "ok"}\')\n',
        encoding="utf-8",
    )
    queue_file = tmp_path / "queue.tsv"
    queue_file.write_text(
        "q-umb\tOMN-17427\tomnimarket\tlab\t-\tfix the readers\\nticket-criteria: OMN-17427\\n> AC1: c -- falsifier: f\\nproves: AC1\tsonnet\n"
        "q-kid\tOMN-27001\tomnimarket\tlab\t-\tfix a child ticket\\nticket-criteria: OMN-27001\\n> AC1: c -- falsifier: f\\nproves: AC1\tsonnet\n",
        encoding="utf-8",
    )
    code = _run(
        ["queue-load", "--file", str(queue_file), "--registry-root", str(tmp_path)],
        InMemoryFloorStateStore(),
        {
            "ONEX_LEDGER_BUS_APPEND_COMMAND": f"{sys.executable} {command}",
            "ONEX_HOST_NAME": "a-host",
        },
    )
    assert code == 65
    rows = taken.read_text(encoding="utf-8").splitlines()
    assert len(rows) == 1
    assert (
        " | STATUS | lane=q-umb | state=queue-refused | ticket=OMN-17427 | reason="
        in rows[0]
    )
    assert "umbrella ticket OMN-17427" in rows[0]


def test_a_stored_line_the_plan_finds_malformed_is_told_once_with_its_ticket() -> None:
    lab = _Lab()
    lab.queue.enqueue_documents({"q-bad": "q-bad\tOMN-9\tomnimarket\tlab\t-"})
    told: list[tuple[str, str, str]] = []
    plan_tick(
        lab.queue,
        placer="run-1",
        room=6,
        claimed=set(),
        now=T0,
        bounds=BOUNDS,
        on_refused=lambda lane, ticket, reason: told.append((lane, ticket, reason)),
        places=HandlerQueuePlaces(),
    )
    assert [(lane, ticket) for lane, ticket, _ in told] == [("q-bad", "OMN-9")]
    assert "columns" in told[0][2]


_UMBRELLA = "q-umb\tOMN-17427\tomnimarket\tlab\t-\tfix the readers\\nticket-criteria: OMN-17427\\n> AC1: c -- falsifier: f\\nproves: AC1\tsonnet\n"
_CHILD = "q-kid\tOMN-27001\tomnimarket\tlab\t-\tfix a child ticket\\nRead at: 2026-12-16T03:00:00Z\\nticket-criteria: OMN-27001\\n> AC1: c -- falsifier: f\\nproves: AC1\tsonnet\n"


def _append_script(tmp_path: Path) -> tuple[Path, Path]:
    taken = tmp_path / "rows.txt"
    command = tmp_path / "append.py"
    command.write_text(
        "import sys\n"
        f"open({str(taken)!r}, 'a').write(sys.stdin.read())\n"
        'print(\'{"status": "accepted", "message": "ok"}\')\n',
        encoding="utf-8",
    )
    return command, taken


def test_load_writes_refusal_row_without_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """With no ledger variable in the process, the contract's step_environment carries the append command."""
    command, taken = _append_script(tmp_path)
    real = fill.load_queue_config

    def config(registry_root: str) -> dict[str, object]:
        loaded = real(registry_root)
        env = dict(loaded["step_environment"])
        env["ONEX_LEDGER_BUS_APPEND_COMMAND"] = f"{sys.executable} {command}"
        return {**loaded, "step_environment": env}

    monkeypatch.setattr(fill, "load_queue_config", config)
    queue_file = tmp_path / "queue.tsv"
    queue_file.write_text(_UMBRELLA + _CHILD, encoding="utf-8")
    code = _run(
        ["queue-load", "--file", str(queue_file), "--registry-root", str(tmp_path)],
        InMemoryFloorStateStore(),
        {},
    )
    assert code == 65
    assert "LEDGER-ROW-LOST" not in capsys.readouterr().err
    rows = taken.read_text(encoding="utf-8").splitlines()
    assert len(rows) == 1
    assert " | STATUS | lane=q-umb | state=queue-refused | " in rows[0]


def test_load_answer_names_stored(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    queue_file = tmp_path / "queue.tsv"
    queue_file.write_text(_UMBRELLA + _CHILD, encoding="utf-8")
    _run(
        ["queue-load", "--file", str(queue_file), "--registry-root", str(tmp_path)],
        InMemoryFloorStateStore(),
        {},
    )
    answer = json.loads(capsys.readouterr().out)
    assert answer["stored_names"] == ["q-kid"]
    assert answer["refused_names"] == ["q-umb"]
    assert (answer["read"], answer["stored"]) == (1, 1)


def test_never_started_reason_carries_no_host() -> None:
    """After the maximum sends a never-started refusal carries the lane's newest no-host reason, not the bare phrase."""
    lab = _Lab()
    told: list[tuple[str, str, str]] = []
    no_host = {"q-a": "no host passed admission (capability:terraform)"}

    def plan(run: str, room: int) -> lane_queue.ModelLaneQueuePlan:
        return plan_tick(
            lab.queue,
            placer=run,
            room=room,
            claimed=set(),
            now=lab.now,
            bounds=BOUNDS,
            no_host=no_host,
            send_reader=every_start_failed,
            on_refused=lambda lane, ticket, reason: told.append((lane, ticket, reason)),
            places=HandlerQueuePlaces(),
        )

    lab.launch(plan("run-1", 1), lambda _line: (0, "PLACED"))
    lab.now = T0 + timedelta(seconds=901)
    lab.launch(plan("run-2", 1), lambda _line: (0, "PLACED"))
    lab.now = T0 + timedelta(seconds=1900)
    plan("run-3", 0)
    reason = (lab.queue.row("q-a") or {})["reason"]
    assert reason.startswith("never-started after 2 sends")
    assert "capability:terraform" in reason
    assert [r for lane, _t, r in told if lane == "q-a"] == [reason]


def test_never_started_reason_carries_no_host__a_missing_claim_alone_refuses_nothing() -> (
    None
):
    """The test above keeps its old meaning with a proven failed start; with no proof the line is not refused."""
    lab = _Lab()
    lab.launch(
        plan_tick(
            lab.queue,
            placer="run-1",
            room=1,
            claimed=set(),
            now=lab.now,
            bounds=BOUNDS,
        ),
        lambda _line: (0, "PLACED"),
    )
    lab.now = T0 + timedelta(seconds=90000)
    plan = plan_tick(
        lab.queue,
        placer="run-2",
        room=0,
        claimed=set(),
        now=lab.now,
        bounds=BOUNDS,
        no_host={"q-a": "no host passed admission"},
    )
    assert (plan.never_started, plan.gave_up) == ((), ())
    assert (lab.queue.row("q-a") or {})["state"] == "done"


def test_digest_keeps_the_newest_no_host_reason_per_lane() -> None:
    """A STATUS row with ``status=no-host`` and a reason is kept in the window digest; other STATUS rows are not."""
    rows = [
        {
            "row_type": "STATUS",
            "row_lane": "q-a",
            "raw_row": "2026-12-14T20:00:00Z | STATUS | lane=q-a | status=no-host | reason=no host passed admission (capability:terraform)",
        },
        {
            "row_type": "STATUS",
            "row_lane": "q-a",
            "raw_row": "2026-12-14T20:01:00Z | STATUS | lane=q-a | state=queue-refused | reason=other",
        },
    ]
    digest = fill._digest(rows, "marker")
    assert digest["no_host"] == [
        [
            "q-a",
            "2026-12-14T20:00:00Z",
            "no host passed admission (capability:terraform)",
        ]
    ]
