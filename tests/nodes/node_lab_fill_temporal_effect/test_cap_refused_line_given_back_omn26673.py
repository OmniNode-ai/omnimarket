# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A start the host lane cap refused is not a send: the queue plan gives the line back (OMN-26673).

The launching host writes the lane's CLAIM before the start, so the refused lane has a CLAIM, a TERMINAL that reads
``ended status=failed`` and a STATUS row with ``exit=76`` and the cap's typed code. The rows are read the way the plan
reads them.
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
from tests.nodes.node_lab_fill_temporal_effect.complete_reading import full_reader
from tests.nodes.node_lab_fill_temporal_effect.plan_step import launch_tick

pytestmark = pytest.mark.unit

T0 = datetime(2026, 12, 29, 19, 0, tzinfo=UTC)
QUEUE = "q-a\tOMN-1\tomnimarket\tlab\t-\tfix a\\nROUTE: x\\nkind: analysis\tsonnet\n"
CAP = 'LANE-GUARD-REFUSED {"cap": 3, "code": "host_lane_cap", "host": "h0", "message": "HOST-LANE-CAP h0: 4 running'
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
    host_state_delay_seconds=1800,
)


def _row(kind: str, at: datetime, cells: str) -> dict[str, str]:
    return {
        "row_type": kind,
        "row_lane": "q-a",
        "raw_row": f"{at:%Y-%m-%dT%H:%M:%SZ} | {kind} | lane=q-a | ticket=OMN-1 | {cells}",
    }


def _claim(at: datetime) -> dict[str, str]:
    return _row("CLAIM", at, "actor=script:onex-remote-lane | host=h0 | run=r1")


def _ended(at: datetime, code: int, said: str) -> list[dict[str, str]]:
    """The TERMINAL and the parent's STATUS row the runner writes for a lane that ended ``failed``."""
    text = f"detached lane q-a ended status=failed on host h0 exit={code}; receipt r1.json; {said}"
    return [
        _row(
            "TERMINAL",
            at,
            "outcome=failed | host=h0 | remote lane on h0 ended status=failed engine_rc=75",
        ),
        _row(
            "STATUS",
            at + timedelta(seconds=20),
            f"status=failed | host=h0 | exit={code} | run=r1 | {text}",
        ),
    ]


def _refused_start(at: datetime) -> list[dict[str, str]]:
    return [_claim(at), *_ended(at + timedelta(seconds=30), 76, CAP)]


class _Lab:
    def __init__(self, tmp_path: Path) -> None:
        self.now = T0
        self.ledger: list[dict[str, str]] = []
        self._reader = tmp_path / "reader.py"
        self._config = fill.load_queue_config(str(tmp_path))["lane_rows"]
        self.queue = HandlerFloorFillWorkQueue(
            store=InMemoryFloorStateStore(),
            now=lambda: self.now,
            lease_ttl_seconds=600,
        )
        self.queue.enqueue_documents(lane_queue.read_lines(QUEUE))

    def plan(self, run: str, room: int = 1) -> lane_queue.ModelLaneQueuePlan:
        """The plan step's own reading of the ledger, handed to the plan as the runtime hands it."""
        answer = {"status": "ok", "truncated": False, "rows": self.ledger}
        # The reading of a sent line also asks that its window and row count are echoed back.
        self._reader.write_text(
            "import json, sys\n"
            f"answer = json.loads({json.dumps(answer)!r})\n"
            "query = json.load(sys.stdin)\n"
            "answer['matched'] = len(answer['rows'])\n"
            "answer['window_since'] = query.get('since')\n"
            "answer['window_until'] = query.get('until')\n"
            "print(json.dumps(answer))\n"
        )
        environ = {self._config["command_env"]: f"{sys.executable} {self._reader}"}
        lanes = fill.lane_rows(
            self._config, self.now - timedelta(hours=1), self.now, environ
        )
        return fill.HandlerSentLines.plan_tick(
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
            cap_refused=lanes.cap_refused,
            send_reader=full_reader(self._config, environ, now=lambda: self.now),
            places=HandlerQueuePlaces(),
        )

    def send(self, plan: lane_queue.ModelLaneQueuePlan) -> None:
        launch_tick(
            plan,
            self.queue,
            lambda _line: (0, "PLACED"),
            BOUNDS,
            start_by=T0 + timedelta(days=1),
            now=lambda: self.now,
        )

    def after(self, seconds: int) -> None:
        self.now = T0 + timedelta(seconds=seconds)

    def row(self) -> dict[str, object]:
        return self.queue.row("q-a") or {}


def test_a_start_the_host_lane_cap_refused_is_given_back_once_per_refusal(
    tmp_path: Path,
) -> None:
    lab = _Lab(tmp_path)
    lab.send(lab.plan("run-1"))
    lab.ledger += _refused_start(T0 + timedelta(seconds=5))

    # No room: the line goes back and waits, on the next pass after the refusal, inside the CLAIM grace.
    lab.after(300)
    waiting = lab.plan("run-2", room=0)
    assert waiting.never_started == ("q-a",)
    assert lab.row()["state"] == "released"

    # A later pass sends it: the refused start's CLAIM does not finish the line as already claimed.
    lab.after(600)
    again = lab.plan("run-3")
    assert (again.take, again.already_claimed) == (("q-a",), ())
    assert int(str(lab.row().get("restarts", 0))) == 0
    lab.send(again)
    lab.ledger.append(_claim(T0 + timedelta(seconds=601)))

    # The same refusal is older than the new send, so it gives nothing back a second time.
    lab.after(1800)
    same = lab.plan("run-4")
    assert (same.never_started, same.take, lab.row()["state"]) == ((), (), "done")

    # The new send is refused too: that refusal gives the line back once more.
    lab.ledger += _refused_start(T0 + timedelta(seconds=605))
    lab.after(2100)
    third = lab.plan("run-5")
    assert (third.never_started, third.take) == (("q-a",), ("q-a",))
    assert int(str(lab.row().get("restarts", 0))) == 0


@pytest.mark.parametrize(
    ("code", "said"),
    [
        (1, "the lane ran and failed"),
        (76, "REMOTE-LANE-UNSTARTED kind=other retryable=yes"),
        (76, 'LANE-GUARD-REFUSED {"code": "another_guard_code"}'),
    ],
)
def test_a_lane_that_failed_without_the_cap_is_left_as_it_is(
    tmp_path: Path, code: int, said: str
) -> None:
    lab = _Lab(tmp_path)
    lab.send(lab.plan("run-1"))
    lab.ledger += [
        _claim(T0 + timedelta(seconds=5)),
        *_ended(T0 + timedelta(seconds=35), code, said),
    ]
    lab.after(1800)
    plan = lab.plan("run-2")
    assert (plan.never_started, plan.take, lab.row()["state"]) == ((), (), "done")


@pytest.mark.parametrize(
    "later",
    [
        _claim(T0 + timedelta(seconds=200)),
        _row(
            "STATUS",
            T0 + timedelta(seconds=200),
            "status=handed-off | the lane's later word",
        ),
    ],
    ids=["a-later-claim", "a-newer-status-row"],
)
def test_a_cap_refusal_that_is_not_the_lanes_last_word_gives_nothing_back(
    tmp_path: Path, later: dict[str, str]
) -> None:
    lab = _Lab(tmp_path)
    lab.send(lab.plan("run-1"))
    lab.ledger += [*_refused_start(T0 + timedelta(seconds=5)), later]
    lab.after(1800)
    plan = lab.plan("run-2")
    assert (plan.never_started, plan.take, lab.row()["state"]) == ((), (), "done")


def test_a_cap_refusal_read_by_a_later_pass_than_the_claim_gives_the_line_back(
    tmp_path: Path,
) -> None:
    """The claim alone settles the send as started; the refusal that reads later is still proof it failed."""
    lab = _Lab(tmp_path)
    lab.send(lab.plan("run-1"))
    lab.ledger.append(_claim(T0 + timedelta(seconds=5)))

    lab.after(300)
    assert lab.plan("run-2", room=0).never_started == ()
    assert (lab.row()["state"], lab.row()["start"]) == ("done", "started")

    lab.ledger += _ended(T0 + timedelta(seconds=35), 76, CAP)
    lab.after(600)
    back = lab.plan("run-3", room=0)
    assert (back.never_started, lab.row()["state"]) == (("q-a",), "released")
    assert int(str(lab.row().get("restarts", 0))) == 0

    lab.after(900)
    assert lab.plan("run-4").take == ("q-a",)
