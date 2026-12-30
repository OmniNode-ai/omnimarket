# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A start a host's cap or pressure refused never retires a queue line (OMN-27720).

``recorded_stored_again_lines.json`` holds the recorded ends of lines that had to be stored again by hand on
2026-12-30 UTC: the lane, the exit of its start and, for a cap refusal, the guard's code, cap and running count.
The cap refusal's text comes from the real host guard. A real refusal of the line itself still retires it.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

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
from omnimarket.nodes.node_lane_guard_unit_effect.handlers import (
    handler_lane_guard_unit as guard,
)

pytestmark = pytest.mark.unit

T0 = datetime(2026, 12, 30, 4, 0, tzinfo=UTC)
RECORDED: list[dict[str, Any]] = json.loads(
    (Path(__file__).parent / "recorded_stored_again_lines.json").read_text()
)
CAP_LINES = [r for r in RECORDED if r["exit"] == 76]
BOUNDS = lane_queue.ModelLaneQueueBounds(
    max_parallel=1,
    # One counted try ends a line, so any refusal that spends a try retires it at once.
    max_attempts=1,
    max_stop_answers_in_a_row=1,
    pool_host="lab",
    shortfall_percent=25,
    settle_seconds=900,
    claim_grace_seconds=900,
    claim_lookback_seconds=10800,
    max_restarts=1,
    host_state_delay_seconds=1800,
)


def _line(lane: str, number: int = 1) -> str:
    return (
        f"{lane}\tOMN-{number}\tomnimarket\tlab\t-\tfix {lane}\\nROUTE: x\\n"
        "kind: analysis\tsonnet\n"
    )


def _guard_line(
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    lane: str,
    cap_reader: Callable[[str], int],
) -> str:
    """What the host's own lane guard writes when it does not start ``lane``."""
    handler = guard.HandlerLaneGuardUnit(
        cap_reader=cap_reader, read_table=lambda: [], lock_path=tmp_path / "lock"
    )
    argv = ["--host-name", "h1", "run", "--unit", f"onexlane-{lane}", "--", "true"]
    assert guard.main(argv, handler) != 0
    return capsys.readouterr().err


def _placement(lane: str, guard_line: str) -> str:
    """What a detached placement prints when the start failed: the guard's line is the reason, mid-line."""
    return (
        f"DETACHED lane={lane} pid=1 receipt=r.json out=r.out\n"
        f"PLACEMENT lane={lane} status=failed host=h1 reason="
        f"{' '.join(guard_line.split())[:300]} receipt=r.json\n"
    )


def _unread(_host: str) -> int:
    raise ValueError("no lab host table row")


class _Lab:
    def __init__(self, tmp_path: Path, text: str) -> None:
        self.now = T0
        self.told: list[str] = []
        self.ledger: list[dict[str, str]] = []
        self._reader = tmp_path / "reader.py"
        self._config = fill.load_queue_config(str(tmp_path))["lane_rows"]
        self.queue = HandlerFloorFillWorkQueue(
            store=InMemoryFloorStateStore(),
            now=lambda: self.now,
            lease_ttl_seconds=600,
        )
        self.queue.enqueue_documents(lane_queue.read_lines(text))

    def plan(self, run: str, room: int = 1) -> lane_queue.ModelLaneQueuePlan:
        answer = {"status": "ok", "truncated": False, "rows": self.ledger}
        self._reader.write_text(f"print({json.dumps(answer)!r})\n")
        environ = {self._config["command_env"]: f"{sys.executable} {self._reader}"}
        lanes = fill.lane_rows(
            self._config, self.now - timedelta(hours=1), self.now, environ
        )
        return lane_queue.plan_tick(
            self.queue,
            placer=run,
            room=room,
            claimed=lanes.claimed,
            crashed=lanes.crashed_after_claim(self.now, BOUNDS.claim_lookback_seconds),
            why=lanes.why,
            notes=lanes.notes,
            now=self.now,
            bounds=BOUNDS,
            host_state=lanes.host_state,
            runner_refused=lanes.runner_refused,
            on_refused=lambda lane, _ticket, _why: self.told.append(lane),
            places=HandlerQueuePlaces(),
        )

    def send(
        self, run: str, answers: dict[str, tuple[int, str]], room: int = 1
    ) -> lane_queue.ModelLaneQueueLaunch:
        return lane_queue.launch_tick(
            self.plan(run, room),
            self.queue,
            lambda line: answers[line.lane],
            BOUNDS,
            start_by=T0 + timedelta(days=1),
            now=lambda: self.now,
            on_refused=lambda lane, _ticket, _why: self.told.append(lane),
        )

    def row(self, lane: str) -> dict[str, Any]:
        return dict(self.queue.row(lane) or {})

    def status(self, lane: str, at: datetime, cells: str) -> None:
        self.ledger.append(
            {
                "row_type": "STATUS",
                "row_lane": lane,
                "raw_row": f"{at:%Y-%m-%dT%H:%M:%SZ} | STATUS | lane={lane} | {cells}",
            }
        )


def _assert_waits(lab: _Lab, lane: str) -> None:
    row = lab.row(lane)
    assert (row["state"], row.get("attempts", 0), row.get("restarts", 0)) == (
        "released",
        0,
        0,
    )
    assert lab.queue.pending() == (lane,)
    assert lab.told == []


@pytest.mark.parametrize("recorded", CAP_LINES, ids=[r["lane"] for r in CAP_LINES])
def test_a_recorded_cap_refusal_answered_to_the_queue_leaves_the_line_waiting(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], recorded: dict[str, Any]
) -> None:
    lane = recorded["lane"]
    lab = _Lab(tmp_path, _line(lane))
    said = _placement(lane, _guard_line(capsys, tmp_path, lane, lambda _host: 0))

    first = lab.send("run-1", {lane: (recorded["exit"], said)})
    assert [p.outcome for p in first.placements] == ["release"]
    assert first.placements[0].reason.startswith("PLACEMENT lane=")
    _assert_waits(lab, lane)

    # Refused twice: it still waits, and the next free place starts it.
    lab.send("run-2", {lane: (recorded["exit"], said)})
    _assert_waits(lab, lane)
    assert lab.send("run-3", {lane: (0, "PLACED")}).placed == 1
    assert lab.row(lane)["state"] == "done"


@pytest.mark.parametrize(
    "recorded",
    [r for r in RECORDED if r["exit"] == 75],
    ids=lambda r: r["lane"],
)
def test_a_recorded_no_host_answer_leaves_the_line_waiting(
    tmp_path: Path, recorded: dict[str, Any]
) -> None:
    lane = recorded["lane"]
    lab = _Lab(tmp_path, _line(lane))
    lab.send("run-1", {lane: (75, f"status={recorded['status']} exit=75")})
    _assert_waits(lab, lane)


@pytest.mark.parametrize(
    "said",
    [
        "REMOTE-LANE no host: every host is under memory pressure",
        "REMOTE-LANE no host: every host is over the load bar",
    ],
    ids=["memory-pressure", "load-pressure"],
)
def test_a_pressure_refusal_leaves_the_line_waiting(tmp_path: Path, said: str) -> None:
    lab = _Lab(tmp_path, _line("q-a"))
    lab.send("run-1", {"q-a": (75, said)})
    _assert_waits(lab, "q-a")


def test_a_cap_that_could_not_be_read_leaves_the_line_waiting(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    lab = _Lab(tmp_path, _line("q-a"))
    said = _guard_line(capsys, tmp_path, "q-a", _unread)
    assert "host_lane_cap_unread" in said
    lab.send("run-1", {"q-a": (76, said)})
    _assert_waits(lab, "q-a")


def test_a_very_long_answer_keeps_the_line_and_a_bounded_reason(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    lab = _Lab(tmp_path, _line("q-a"))
    said = _guard_line(capsys, tmp_path, "q-a", lambda _host: 0)
    launch = lab.send("run-1", {"q-a": (76, "x" * 200_000 + "\n" + said)})
    _assert_waits(lab, "q-a")
    assert len(launch.placements[0].reason) < 500


def test_one_full_host_does_not_stop_the_run(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    lab = _Lab(tmp_path, _line("q-a", 1) + _line("q-b", 2))
    said = _guard_line(capsys, tmp_path, "q-a", lambda _host: 0)
    launch = lab.send("run-1", {"q-a": (76, said), "q-b": (0, "PLACED")}, room=2)
    assert {p.lane: p.outcome for p in launch.placements} == {
        "q-a": "release",
        "q-b": "placed",
    }


@pytest.mark.parametrize(
    ("code", "said"),
    [
        (3, "REFUSED OMN-1: the ticket is held"),
        (3, 'REFUSED the brief quotes LANE-GUARD-REFUSED {"code": "host_lane_cap"}'),
        (76, "REMOTE-LANE-UNSTARTED kind=hook retryable=yes reason=a hook blocked it"),
        (76, 'LANE-GUARD-REFUSED {"code": "another_guard_code"}'),
        (76, 'LANE-GUARD-REFUSED {"cap": 3}'),
        (76, ""),
    ],
    ids=[
        "the-lines-own-refusal",
        "a-quoted-guard-line",
        "unstarted-for-another-cause",
        "another-guard-code",
        "no-code",
        "no-output",
    ],
)
def test_a_refusal_that_is_not_the_hosts_cap_retires_as_before(
    tmp_path: Path, code: int, said: str
) -> None:
    lab = _Lab(tmp_path, _line("q-a"))
    launch = lab.send("run-1", {"q-a": (code, said)})
    assert [p.outcome for p in launch.placements] == ["refuse"]
    assert (lab.row("q-a")["state"], lab.told) == ("refused", ["q-a"])


def test_a_refused_start_read_from_its_runner_row_leaves_the_line_waiting(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The runner's row names no host: the line, already answered placed, is judged from the row's words."""
    lab = _Lab(tmp_path, _line("q-a"))
    lab.send("run-1", {"q-a": (0, "PLACED")})
    said = _guard_line(capsys, tmp_path, "q-a", lambda _host: 0).strip()
    lab.status(
        "q-a",
        T0 + timedelta(seconds=30),
        f"status=failed | host=none | exit=76 | detached lane q-a ended; {said}",
    )
    lab.now = T0 + timedelta(seconds=300)
    lab.plan("run-2")
    assert lab.row("q-a")["state"] in ("released", "leased")
    assert (lab.row("q-a").get("attempts", 0), lab.told) == (0, [])


@pytest.mark.parametrize("cap_code", ["host_lane_cap", "host_lane_cap_unread"])
def test_a_cap_refusal_after_the_send_never_uses_up_the_lines_sends(
    tmp_path: Path, cap_code: str
) -> None:
    """The start is refused after the queue was answered: every such refusal gives the line back."""
    lab = _Lab(tmp_path, _line("q-a"))
    for pass_number in range(4):
        sent_at = T0 + timedelta(seconds=1800 * pass_number)
        lab.now = sent_at
        lab.send(f"run-{pass_number}", {"q-a": (0, "PLACED")})
        assert lab.row("q-a")["state"] == "done"
        lab.status(
            "q-a",
            sent_at + timedelta(seconds=30),
            "status=failed | host=h1 | exit=76 | run=r1 | detached lane q-a ended; "
            f'LANE-GUARD-REFUSED {{"code": "{cap_code}", "host": "h1"}}',
        )
        lab.now = sent_at + timedelta(seconds=1200)
        lab.plan(f"give-back-{pass_number}", room=0)
        assert lab.row("q-a")["state"] == "released"
    assert (lab.row("q-a").get("restarts", 0), lab.told) == (0, [])


def test_a_row_with_another_exit_that_quotes_the_cap_code_is_left_as_it_is(
    tmp_path: Path,
) -> None:
    lab = _Lab(tmp_path, _line("q-a"))
    lab.send("run-1", {"q-a": (0, "PLACED")})
    lab.ledger.append(
        {
            "row_type": "CLAIM",
            "row_lane": "q-a",
            "raw_row": f"{T0 + timedelta(seconds=5):%Y-%m-%dT%H:%M:%SZ} | CLAIM | "
            "lane=q-a | actor=script:onex-remote-lane | host=h1 | run=r1",
        }
    )
    lab.status(
        "q-a",
        T0 + timedelta(seconds=30),
        "status=failed | host=h1 | exit=1 | the lane ran and printed "
        'LANE-GUARD-REFUSED {"code": "host_lane_cap"}',
    )
    lab.now = T0 + timedelta(seconds=1200)
    lab.plan("run-2", room=0)
    assert lab.row("q-a")["state"] == "done"
