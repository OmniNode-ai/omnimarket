# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28592 AC1, through the real plan and launch over the store in memory."""

from __future__ import annotations

import sys
from collections.abc import Callable, Mapping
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
from tests.nodes.node_lab_fill_temporal_effect import plan_step as lane_queue
from tests.nodes.node_lab_fill_temporal_effect.test_second_lane_lease_omn24049 import (
    _BRIEF as _PR_BRIEF,
)
from tests.nodes.node_lab_fill_temporal_effect.test_second_lane_lease_omn24049 import (
    _line as _pr_line,
)
from tests.nodes.node_lab_fill_temporal_effect.test_second_lane_lease_omn24049 import (
    _plan_of,
    _second,
)
from tests.nodes.node_lab_fill_temporal_effect.test_second_lane_lease_omn24049 import (
    _queue as _lane_queue_of,
)

pytestmark = pytest.mark.unit

T0 = datetime(2026, 12, 14, 20, 0, tzinfo=UTC)
FIT = "\\nticket-criteria: OMN-{n}\\n> AC1: c -- falsifier: f\\nproves: AC1"
BOUNDS = lane_queue.ModelLaneQueueBounds(
    max_parallel=2,
    max_attempts=3,
    max_stop_answers_in_a_row=3,
    pool_host="lab",
    shortfall_percent=25,
    settle_seconds=900,
    claim_grace_seconds=900,
    claim_lookback_seconds=10800,
    max_restarts=1,
)
PLACED = (0, "PLACED")
_TOO_LARGE_OVER_ONE = """\
import json, sys
query = json.load(sys.stdin)
if len(query["lanes"]) > 1:
    sys.exit("the answer is 9 bytes against the bound of 1 bytes")
answer = {"status": "ok", "truncated": False, "rows": [], "matched": 0}
print(json.dumps({**answer, "window_until": query["until"]}))
"""


def _line(lane: str, ticket: int) -> str:
    return f"{lane}\tOMN-{ticket}\tomnimarket\tlab\t-\tfix it{FIT.format(n=ticket)}\tsonnet\n"


def _stamp(at: datetime) -> str:
    return at.strftime("%Y-%m-%dT%H:%M:%SZ")


def _row(kind: str, lane: str, at: datetime, cells: str = "") -> dict[str, str]:
    return {
        "row_type": kind,
        "row_lane": lane,
        "raw_row": f"{_stamp(at)} | {kind} | lane={lane}{cells}",
    }


class _Lab:
    def __init__(self, *lanes: tuple[str, int]) -> None:
        self.now = T0
        self.queue = HandlerFloorFillWorkQueue(
            store=InMemoryFloorStateStore(),
            now=lambda: self.now,
            lease_ttl_seconds=600,
        )
        self.queue.enqueue_documents(
            lane_queue.read_lines(
                "".join(_line(*each) for each in lanes or [("q-a", 1)])
            )
        )
        self.sent: list[str] = []
        self.answer: tuple[int, str] | None = PLACED
        self.ledger: list[dict[str, str]] = []
        self.owed: list[str] = []

    def at(self, seconds: int) -> _Lab:
        self.now = T0 + timedelta(seconds=seconds)
        return self

    def _reader(self) -> Callable[[Mapping[str, datetime]], Mapping[str, Any]]:
        from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.handler_record_reading import (
            send_reading,
        )
        from omnimarket.nodes.node_lab_fill_temporal_effect.runtime_lane_queue_fill import (
            _end_identity,
        )

        def read(sent: Mapping[str, datetime]) -> Mapping[str, Any]:
            found = {
                lane: send_reading(
                    at,
                    [row for row in self.ledger if row["row_lane"] == lane],
                    end_kind=_end_identity,
                )
                for lane, at in sent.items()
            }
            return {lane: each for lane, each in found.items() if each is not None}

        return read

    def run(
        self, run: str, room: int = 1, **more: Any
    ) -> lane_queue.ModelLaneQueuePlan:
        """One pass: plan, then launch what it leased."""
        more.setdefault("send_reader", self._reader())
        plan = lane_queue.plan_tick(
            self.queue,
            placer=run,
            room=room,
            claimed=more.pop("claimed", set()),
            now=self.now,
            bounds=BOUNDS,
            **more,
        )

        def place(line: lane_queue.ModelLaneQueueLine) -> tuple[int, str] | None:
            self.sent.append(line.lane)
            return self.answer

        lane_queue.launch_tick(
            plan,
            self.queue,
            place,
            BOUNDS,
            start_by=T0 + timedelta(days=99),
            now=lambda: self.now,
        )
        return plan

    def read(
        self, run: str, room: int = 1, **more: Any
    ) -> lane_queue.ModelLaneQueuePlan:
        """A pass that reads the ledger by lane and keeps the status rows it owes."""
        return self.run(
            run,
            room,
            send_reader=self._reader(),
            on_transition=self.owed.append,
            **more,
        )

    def row(self, lane: str = "q-a") -> dict[str, Any]:
        return self.queue.row(lane) or {}


@pytest.mark.parametrize("seconds", [599, 600, 899, 900, 901, 1200, 90000])
def test_missing_claim_sends_nothing_twice_after_a_placed_send(seconds: int) -> None:
    lab = _Lab()
    lab.run("run-1")
    lab.at(seconds).run("run-2")
    assert lab.sent == ["q-a"]
    assert lab.row()["state"] == "done"
    assert int(lab.row().get("restarts", 0)) == 0


@pytest.mark.parametrize("seconds", [599, 600, 899, 900, 901, 1200, 90000])
def test_missing_claim_sends_nothing_twice_after_an_unsettled_send(
    seconds: int,
) -> None:
    lab = _Lab()
    lab.answer = None
    lab.run("run-1")
    lab.at(seconds).run("run-2")
    assert lab.sent == ["q-a"]


def _refused_on_host(at: datetime) -> dict[str, Any]:
    said = "status=intake-refused exit=2\nREFUSED SITE-UNDECLARED the line"
    return {"runner_refused": {"q-a": (at, 2, said)}}


@pytest.mark.parametrize("answer", [PLACED, None])
def test_missing_claim_sends_nothing_twice_but_a_refused_start_is_judged(
    answer: tuple[int, str] | None,
) -> None:
    lab = _Lab()
    lab.answer = answer
    lab.run("run-1")
    plan = lab.at(1200).read("run-2", **_refused_on_host(T0 + timedelta(seconds=60)))
    assert lab.row()["state"] == "refused"
    assert "q-a" in plan.gave_up


@pytest.mark.parametrize("answer", [PLACED, None])
def test_missing_claim_sends_nothing_twice_but_a_host_refusal_is_sent_again_uncharged(
    answer: tuple[int, str] | None,
) -> None:
    lab = _Lab()
    lab.answer = answer
    lab.run("run-1")
    lab.answer = PLACED
    refusal = {"q-a": (T0 + timedelta(seconds=60), "no-host")}
    lab.at(1200).read("run-2", host_state=refusal)
    assert lab.sent == ["q-a", "q-a"]
    assert int(lab.row().get("restarts", 0)) == 0
    assert lab.row()["send_no"] == 2
    # The same old refusal row proves nothing about the second send.
    lab.at(3000).read("run-3", host_state=refusal)
    assert lab.sent == ["q-a", "q-a"]


def test_missing_claim_sends_nothing_twice_and_a_crash_is_sent_again_as_before() -> (
    None
):
    lab = _Lab()
    lab.run("run-1")
    ended = T0 + timedelta(seconds=60)
    lab.ledger = [_row("TERMINAL", "q-a", ended, " | outcome=blocked")]
    lab.at(1200).read("run-2", crashed={"q-a": ended})
    assert lab.sent == ["q-a", "q-a"]
    assert int(lab.row().get("restarts", 0)) == 1


def test_missing_claim_sends_nothing_twice_holds_without_a_charge() -> None:
    lab = _Lab()
    lab.answer = None
    lab.run("run-1")
    for n, seconds in enumerate((1200, 2400, 90000), start=2):
        lab.at(seconds).read(f"run-{n}")
    row = lab.row()
    assert lab.sent == ["q-a"]
    assert (int(row.get("restarts", 0)), int(row.get("attempts", 0))) == (0, 0)
    assert row["held_reason"]


def test_missing_claim_sends_nothing_twice_until_the_owed_row_is_accepted() -> None:
    lab = _Lab()
    lab.run("run-1")
    lab.at(1200).read("run-2")
    lab.at(1800).read("run-3")
    first, again = lab.owed
    cell = "transition=q-a/1/held"
    assert cell in first
    assert cell in again
    assert "state=queue-held " in first
    assert lab.queue.clear_pending("q-a", "q-a/2/held") is False
    assert lab.queue.clear_pending("q-a", "q-a/1/held") is True
    lab.at(9000).read("run-4")
    assert len(lab.owed) == 2


def test_missing_claim_sends_nothing_twice_when_the_end_comes_hours_later() -> None:
    lab = _Lab()
    lab.run("run-1")
    lab.at(1200).read("run-2")
    lab.queue.clear_pending("q-a", "q-a/1/held")
    ended = T0 + timedelta(hours=5)
    lab.ledger = [_row("TERMINAL", "q-a", ended, " | outcome=done")]
    lab.at(6 * 3600).read("run-3")
    assert lab.sent == ["q-a"]
    assert lab.row()["start"] == "started"
    assert "transition=q-a/1/started" in lab.owed[-1]


def test_missing_claim_sends_nothing_twice_keeps_the_ticket_of_a_held_line_busy() -> (
    None
):
    lab = _Lab(("q-a", 1), ("q-b", 1))
    lab.run("run-1")
    plan = lab.at(30 * 86400).read("run-2", room=5)
    assert plan.take == ()
    assert lab.sent == ["q-a"]


def test_missing_claim_sends_nothing_twice_and_a_retired_line_frees_its_ticket() -> (
    None
):
    lab = _Lab(("q-a", 1), ("q-b", 1))
    lab.run("run-1")
    lab.at(1200).read("run-2")
    lane_queue.retire_line(
        lab.queue,
        "q-a",
        "operator",
        "checked: it never ran",
        holds_claim=lambda _: False,
    )
    lab.at(1800).read("run-3")
    assert lab.sent == ["q-a", "q-b"]
    assert lab.row()["state"] == "refused"


def _unnumbered(lab: _Lab) -> None:
    """Rewrite the row as one stored before sends were numbered."""
    read = lab.queue._store.load("workqueue:lease:q-a")
    row = {k: v for k, v in lab.row().items() if k not in ("send_no", "start")}
    lab.queue._write("q-a", read.version, row)


@pytest.mark.parametrize("answer", [PLACED, None])
def test_missing_claim_sends_nothing_twice_for_a_line_from_before(
    answer: tuple[int, str] | None,
) -> None:
    lab = _Lab()
    lab.answer = answer
    lab.run("run-1")
    _unnumbered(lab)
    lab.at(90000).read("run-2")
    lab.queue.clear_pending("q-a", "q-a/0/held")
    lab.at(99000).read("run-3")
    assert lab.sent == ["q-a"]
    assert len(lab.owed) == 1


def test_missing_claim_sends_nothing_twice_and_an_old_reading_changes_nothing() -> None:
    lab = _Lab()
    lab.run("run-1")
    assert lab.queue.settle_start("q-a", 0, "failed") is False
    assert lab.queue.hold("q-a", 2, "no") is False
    assert lab.row()["start"] == "unresolved"


def test_missing_claim_sends_nothing_twice_and_an_old_line_with_a_claim_is_not_held() -> (
    None
):
    lab = _Lab()
    lab.run("run-1")
    _unnumbered(lab)
    lab.ledger = [_row("CLAIM", "q-a", T0 + timedelta(seconds=60))]
    lab.at(90000).read("run-2")
    assert lab.row()["start"] == "started"
    assert lab.owed == []


def test_missing_claim_sends_nothing_twice_and_an_old_runs_end_settles_nothing() -> (
    None
):
    lab = _Lab()
    lab.run("run-1")
    lab.ledger = [
        _row("CLAIM", "q-a", T0 - timedelta(seconds=600), " | run=r1"),
        _row("TERMINAL", "q-a", T0 + timedelta(seconds=60), " | run=r1"),
    ]
    lab.at(1200).read("run-2")
    assert lab.row()["start"] == "unresolved"
    assert lab.sent == ["q-a"]


def test_missing_claim_sends_nothing_twice_and_a_refused_placement_is_recorded() -> (
    None
):
    lab = _Lab()
    lab.answer = (75, "status=no-host exit=75")
    lab.run("run-1")
    assert (lab.row()["send_no"], lab.row()["start"]) == (1, "failed")


def test_missing_claim_sends_nothing_twice_when_the_reading_by_lane_is_too_large(
    tmp_path: Path,
) -> None:
    from omnimarket.nodes.node_lab_fill_temporal_effect.runtime_lane_queue_fill import (
        send_reader,
    )

    script = tmp_path / "read.py"
    script.write_text(_TOO_LARGE_OVER_ONE, encoding="utf-8")
    read = send_reader(
        {
            "command_env": "READ",
            "command_args": [],
            "timeout_seconds": 60,
            "row_limit": 100,
        },
        {"READ": f"{sys.executable} {script}"},
    )
    found = read({"q-a": T0, "q-b": T0})
    assert sorted(found) == ["q-a", "q-b"]


def test_missing_claim_sends_nothing_twice_keeps_the_pull_request_of_a_held_line_busy() -> (
    None
):
    """A send with no claim read keeps its pull request busy, so no second lane of it goes out (OMN-24049)."""
    queue = _lane_queue_of(
        _pr_line("q-1", _PR_BRIEF.format(n="q-1"), "omnimarket#7"),
        _second("q-2", "omnimarket#7"),
    )
    queue._now = lambda: T0 - timedelta(hours=2)
    assert queue.lease("q-1", "run-0")
    assert queue.mark_started("q-1", "run-0")
    queue._now = lambda: T0
    plan = _plan_of(queue)
    assert plan.take == ()
    assert queue.row("q-1")["start"] == "unresolved"
