# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A line whose runner refused it on the host ends with the runner's own words, never as a silent done (OMN-26673).

The supervisor runs on a lab host, so its refusal comes after the placement was answered. 2026-12-22T00:55Z two lines were
refused on the host (``status=mint-refused``), read ``done`` in the queue, and the plan sent them again unchanged.
"""

from __future__ import annotations

import json
import sys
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

pytestmark = pytest.mark.unit

T0 = datetime(2026, 12, 22, 0, 50, tzinfo=UTC)
QUEUE = "q-a\tOMN-1\tomnimarket\tlab\t-\tfix a\\nROUTE: x\\nkind: analysis\tsonnet\n"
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
MINT = (
    "status=mint-refused | host=none | exit=2 | run=rlane-q-a-4901c5 | receipt=/r.json | detached lane q-a ended "
    "status=mint-refused on host none exit=2; receipt /r.json; REMOTE-LANE-MINT-REFUSED the brief asks the lane to mint a ticket"
)
KEPT_OUT = (
    "status=controller-keeps-out | host=none | exit=2 | run=rlane-q-a-d88d18 | receipt=/r.json | detached lane q-a ended "
    "status=controller-keeps-out on host none exit=2; receipt /r.json"
)
FAULT = "status=prerequisite-unavailable | host=none | exit=70 | detached lane q-a ended; no login"


def _lanes(tmp_path: Path, at: datetime, cells: str) -> fill.ModelLaneRows:
    cfg = fill.load_queue_config(str(tmp_path))["lane_rows"]
    row = {
        "row_type": "STATUS",
        "row_lane": "q-a",
        "raw_row": f"{at:%Y-%m-%dT%H:%M:%SZ} | STATUS | lane=q-a | {cells}",
    }
    reader = tmp_path / "reader.py"
    answer = {"status": "ok", "truncated": False, "rows": [row]}
    reader.write_text(f"import json\nprint(json.dumps({answer!r}))\n")
    environ = {cfg["command_env"]: f"{sys.executable} {reader}"}
    return fill.lane_rows(cfg, T0, T0 + timedelta(minutes=9), environ)


class _Lab:
    def __init__(self) -> None:
        self.now = T0
        self.told: list[tuple[str, str, str]] = []
        self.queue = HandlerFloorFillWorkQueue(
            store=InMemoryFloorStateStore(),
            now=lambda: self.now,
            lease_ttl_seconds=600,
        )
        self.queue.enqueue_documents(lane_queue.read_lines(QUEUE))
        lane_queue.launch_tick(
            self.plan("run-1", None),
            self.queue,
            lambda _line: (0, "PLACED"),
            BOUNDS,
            start_by=T0 + timedelta(days=1),
            now=lambda: self.now,
        )

    def plan(
        self, run: str, lanes: fill.ModelLaneRows | None
    ) -> lane_queue.ModelLaneQueuePlan:
        return plan_tick(
            self.queue,
            placer=run,
            room=1,
            claimed=set(),
            now=self.now,
            bounds=BOUNDS,
            runner_refused=lanes.runner_refused if lanes else None,
            on_refused=lambda *said: self.told.append(said),
            places=HandlerQueuePlaces(),
        )

    def row(self) -> dict[str, object]:
        return self.queue.row("q-a") or {}


@pytest.mark.parametrize(
    ("cells", "words"),
    [(MINT, "REMOTE-LANE-MINT-REFUSED"), (KEPT_OUT, "controller-keeps-out")],
)
def test_a_refusal_on_the_host_ends_the_line_at_the_next_plan_with_its_words(
    tmp_path: Path, cells: str, words: str
) -> None:
    lab = _Lab()
    assert lab.row()["state"] == "done"
    lab.now = T0 + timedelta(minutes=9)
    plan = lab.plan("run-2", _lanes(tmp_path, T0 + timedelta(minutes=5), cells))
    assert (plan.take, plan.gave_up) == ((), ("q-a",))
    assert lab.row()["state"] == "refused"
    assert words in str(lab.row()["reason"])
    assert [(lane, ticket) for lane, ticket, _ in lab.told] == [("q-a", "OMN-1")]


def test_a_fault_of_the_host_puts_the_line_back_and_an_older_refusal_is_ignored(
    tmp_path: Path,
) -> None:
    lab = _Lab()
    lab.now = T0 + timedelta(minutes=9)
    # A refusal older than the line's last send is an earlier life of the line.
    old = _lanes(tmp_path, T0 - timedelta(seconds=0), MINT)
    assert lab.plan("run-2", old).gave_up == ()
    assert lab.row()["state"] == "done"
    lab.plan("run-3", _lanes(tmp_path, T0 + timedelta(minutes=5), FAULT))
    assert lab.row()["state"] in ("released", "leased")
    assert lab.told == []


def test_a_no_host_or_host_state_end_is_not_a_refusal_of_the_line(
    tmp_path: Path,
) -> None:
    at = T0 + timedelta(minutes=5)
    for cells in (
        "status=no-host | exit=75 | host=none | reason=r",
        "status=done | exit=0 | host=lab-a",
        "status=failed | exit=1 | host=lab-a",
    ):
        assert _lanes(tmp_path, at, cells).runner_refused == {}
    assert json.dumps(sorted(_lanes(tmp_path, at, MINT).runner_refused)) == '["q-a"]'


def test_a_lane_the_host_failed_before_its_engine_ran_is_sent_again_and_a_failed_run_is_not() -> (
    None
):
    """2026-12-22T02:41Z three lanes ended ``failed`` on a host whose settings read timed out; their lines were lost."""
    row = "2026-12-22T02:41:25Z | TERMINAL | lane=q-a | friction=none | outcome=failed | remote lane on lab-a ended "
    never_ran = {"raw_row": f"{row}status=write-guard-refresh-failed engine_rc=None"}
    ran = {"raw_row": f"{row}status=failed engine_rc=1"}
    assert fill._end_why(never_ran) == "ended-failed"
    assert fill._end_why(ran) == ""
