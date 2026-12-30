# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A start a host turned away never retires its line (OMN-27720, the host_refusal_keeps_the_line cases).

The host lane cap turns a start away in two ways the queue reads. The placement has already answered, so the lane's only
last word is its TERMINAL row; or the placement itself answers exit 76 with the guard's ``LANE-GUARD-REFUSED`` line.
Either way the line waits and is sent again. A lane that ran, or that the runner refused for the line's own reason, is
settled as before. The recorded lanes are read from ``recorded_start_refusals_2026_12_30.json``.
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
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.handler_refused_starts import (
    HandlerRefusedStarts,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.placement_verdict import (
    judge,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_refused_starts import (
    ModelRefusedStartsRequest,
)

pytestmark = pytest.mark.unit

RECORDED = json.loads(
    Path(__file__)
    .with_name("recorded_start_refusals_2026_12_30.json")
    .read_text(encoding="utf-8")
)["refused"]
T0 = datetime(2026, 12, 30, 5, 0, tzinfo=UTC)
REFUSED_TEXT = "remote lane on h0 ended status=failed engine_rc=75; receipt r1.json"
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
    max_host_state_ends=3,
    host_state_delay_seconds=1800,
)


class _Lab:
    """One queued line, the ledger rows its lane wrote, and the plan step that reads them the way the runtime does."""

    def __init__(
        self, tmp_path: Path, lane: str = "q-a", ticket: str = "OMN-1"
    ) -> None:
        self.lane, self.ticket = lane, ticket
        self.now = T0
        self.ledger: list[dict[str, str]] = []
        self._reader = tmp_path / "reader.py"
        self._config = fill.load_queue_config(str(tmp_path))["lane_rows"]
        self.queue = HandlerFloorFillWorkQueue(
            store=InMemoryFloorStateStore(),
            now=lambda: self.now,
            lease_ttl_seconds=600,
        )
        self.queue.enqueue_documents(
            lane_queue.read_lines(
                f"{lane}\t{ticket}\tomnimarket\tlab\t-\tfix a\\nROUTE: x\\nkind: analysis\tsonnet\n"
            )
        )

    def row(self) -> dict[str, object]:
        return self.queue.row(self.lane) or {}

    def write(self, kind: str, at: datetime, cells: str) -> None:
        self.ledger.append(
            {
                "row_type": kind,
                "row_lane": self.lane,
                "raw_row": f"{at:%Y-%m-%dT%H:%M:%SZ} | {kind} | lane={self.lane} | ticket={self.ticket} | {cells}",
            }
        )

    def claim(self, at: datetime) -> None:
        self.write("CLAIM", at, "actor=script:onex-remote-lane | host=h0 | run=r1")

    def terminal(
        self, at: datetime, outcome: str = "failed", text: str = REFUSED_TEXT
    ) -> None:
        self.write("TERMINAL", at, f"outcome={outcome} | host=h0 | {text}")

    def plan(self, run: str) -> lane_queue.ModelLaneQueuePlan:
        answer = {"status": "ok", "truncated": False, "rows": self.ledger}
        self._reader.write_text(f"print({json.dumps(answer)!r})\n")
        environ = {self._config["command_env"]: f"{sys.executable} {self._reader}"}
        lanes = fill.lane_rows(
            self._config, self.now - timedelta(hours=1), self.now, environ
        )
        return lane_queue.plan_tick(
            self.queue,
            placer=run,
            room=1,
            claimed=lanes.claimed,
            crashed=lanes.crashed_after_claim(self.now, BOUNDS.claim_lookback_seconds),
            why=lanes.why,
            notes=lanes.notes,
            now=self.now,
            bounds=BOUNDS,
            host_state=lanes.host_state,
            runner_refused=lanes.runner_refused,
            places=HandlerQueuePlaces(),
        )

    def send(
        self, plan: lane_queue.ModelLaneQueuePlan, answer: tuple[int, str] = (0, "ok")
    ) -> None:
        lane_queue.launch_tick(
            plan,
            self.queue,
            lambda _line: answer,
            BOUNDS,
            start_by=self.now + timedelta(days=1),
            now=lambda: self.now,
        )

    def sent_then_ended(
        self, outcome: str = "failed", text: str = REFUSED_TEXT
    ) -> None:
        """One send, its CLAIM, its TERMINAL twenty seconds later, and the next pass five minutes on."""
        self.send(self.plan(f"run-{len(self.ledger)}"))
        self.claim(self.now + timedelta(seconds=5))
        self.terminal(self.now + timedelta(seconds=25), outcome, text)
        self.now += timedelta(seconds=300)


@pytest.mark.parametrize("recorded", RECORDED, ids=[r["lane"] for r in RECORDED])
def test_a_recorded_start_refusal_leaves_the_line_waiting_and_it_is_sent_again(
    tmp_path: Path, recorded: dict[str, str]
) -> None:
    lab = _Lab(tmp_path, recorded["lane"], recorded["ticket"])
    lab.sent_then_ended()

    plan = lab.plan("next")

    assert plan.never_started == (recorded["lane"],)
    assert plan.take == (recorded["lane"],)
    assert plan.already_claimed == ()
    assert lab.row().get("restarts") == 0


def test_no_count_of_refusals_retires_the_line_and_from_the_third_it_waits(
    tmp_path: Path,
) -> None:
    lab = _Lab(tmp_path)
    for _ in range(12):
        lab.sent_then_ended()
        lab.plan(f"look-{len(lab.ledger)}")
        assert lab.row()["state"] != "refused"
        lab.now += timedelta(seconds=BOUNDS.host_state_delay_seconds)
    assert lab.row()["host_state_ends"] == 12
    assert (lab.row()["restarts"], lab.row()["attempts"]) == (0, 0)


def test_a_refusal_already_given_back_does_not_give_back_the_next_send(
    tmp_path: Path,
) -> None:
    lab = _Lab(tmp_path)
    lab.sent_then_ended()
    lab.send(lab.plan("second"))

    lab.now += timedelta(seconds=60)
    plan = lab.plan("third")

    assert (plan.never_started, plan.take, lab.row()["state"]) == ((), (), "done")


@pytest.mark.parametrize(
    ("outcome", "text"),
    [
        ("done", REFUSED_TEXT),
        (
            "failed",
            "remote lane on h0 ended status=failed engine_rc=0; receipt r1.json",
        ),
        (
            "failed",
            "remote lane on h0 ended status=failed engine_rc=750; receipt r1.json",
        ),
        (
            "failed",
            "remote lane on h0 ended status=lane-timeout engine_rc=75; receipt r1.json",
        ),
        ("failed", "the lane ran its tests and they failed"),
        ("failed", ""),
        ("failed", f"blocker=an earlier row read: {REFUSED_TEXT}"),
    ],
    ids=[
        "done",
        "no-turns",
        "a-longer-code",
        "it-ran",
        "ran-and-failed",
        "no-words",
        "quoted",
    ],
)
def test_a_lane_that_was_not_turned_away_stays_retired(
    tmp_path: Path, outcome: str, text: str
) -> None:
    lab = _Lab(tmp_path)
    lab.sent_then_ended(outcome, text)

    plan = lab.plan("next")

    assert (plan.never_started, plan.take, lab.row()["state"]) == ((), (), "done")


@pytest.mark.parametrize(
    ("kind", "cells"),
    [
        ("CLAIM", "actor=script:onex-remote-lane | host=h0 | run=r2"),
        ("STATUS", "status=handed-off | the lane's later word"),
    ],
    ids=["a-later-claim", "a-later-status-row"],
)
def test_a_refusal_that_is_not_the_lanes_last_word_gives_nothing_back(
    tmp_path: Path, kind: str, cells: str
) -> None:
    lab = _Lab(tmp_path)
    lab.sent_then_ended()
    lab.write(kind, lab.now - timedelta(seconds=60), cells)

    plan = lab.plan("next")

    assert (plan.never_started, plan.take, lab.row()["state"]) == ((), (), "done")


def test_the_same_terminal_written_twice_gives_the_line_back_once(
    tmp_path: Path,
) -> None:
    lab = _Lab(tmp_path)
    lab.sent_then_ended()
    lab.ledger.append(lab.ledger[-1])

    plan = lab.plan("next")

    assert plan.never_started == ("q-a",)
    assert lab.row()["host_state_ends"] == 1


def test_a_terminal_with_no_line_in_the_queue_changes_nothing(tmp_path: Path) -> None:
    lab = _Lab(tmp_path)
    lab.lane = "q-unqueued"
    lab.claim(T0)
    lab.terminal(T0 + timedelta(seconds=20))
    lab.lane = "q-a"

    plan = lab.plan("next")

    assert (plan.never_started, plan.take) == ((), ("q-a",))


def test_an_hour_kept_without_the_refusals_is_read_again() -> None:
    """A window digest stored before this reading held no TERMINAL refusals, so it is not used."""

    class _Cache:
        def document(self, item: str) -> str | None:
            return json.dumps({"marker": "m", "shape": 12})

        def put_document(self, item: str, text: str) -> None: ...

    assert fill._cached_digest(_Cache(), T0, "m") is None


GUARD_LINE = (
    "PLACEMENT lane=q-a status=failed host=h0 reason=LANE-GUARD-REFUSED "
    '{"cap": 3, "code": "host_lane_cap", "message": "HOST-LANE-CAP h0: 3 running lane units, cap 3"} receipt=r1.json'
)


@pytest.mark.parametrize("attempts", [0, 2, 40])
def test_a_placement_that_answers_the_guard_refusal_puts_the_line_back(
    attempts: int,
) -> None:
    verdict = judge("fix a", "-", 76, GUARD_LINE, attempts=attempts, max_attempts=3)

    assert (verdict.action, verdict.counted, verdict.stops_run) == (
        "release",
        False,
        False,
    )
    assert verdict.delay_seconds > 0
    assert (verdict.brief, verdict.pr) == ("fix a", "-")
    assert "LANE-GUARD-REFUSED" in verdict.reason


@pytest.mark.parametrize(
    ("code", "output"),
    [
        (76, "REFUSED the brief names no falsifier"),
        (1, GUARD_LINE),
    ],
    ids=["a-refusal-of-the-line", "a-lane-that-ran"],
)
def test_any_other_refusal_still_ends_the_line(code: int, output: str) -> None:
    verdict = judge("fix a", "-", code, output, attempts=0, max_attempts=3)

    assert verdict.action == "refuse"


@pytest.mark.parametrize(
    "output",
    [
        "PLACEMENT lane=q-a status=no-host reason=every host is over the memory or load bar",
        "PLACEMENT lane=q-a status=no-host reason=memory pressure on every host",
    ],
    ids=["load", "memory"],
)
def test_a_memory_or_load_refusal_puts_the_line_back(output: str) -> None:
    verdict = judge("fix a", "-", 75, output, attempts=40, max_attempts=3)

    assert (verdict.action, verdict.counted) == ("release", False)


@pytest.mark.parametrize(
    ("code", "output", "action"),
    [(1, "", "release"), (76, "", "release"), (70, "REFUSED the brief", "refuse")],
    ids=["empty-output", "unstarted-with-no-words", "the-runner-s-own-refusal"],
)
def test_an_answer_with_no_guard_line_is_judged_as_before(
    code: int, output: str, action: str
) -> None:
    verdict = judge("fix a", "-", code, output, attempts=0, max_attempts=3)

    assert (verdict.action, verdict.counted) == (action, True)


def test_a_no_place_answer_read_from_the_words_alone_puts_the_line_back() -> None:
    verdict = judge(
        "fix a", "-", 1, "status=no-host exit=75", attempts=40, max_attempts=3
    )

    assert (verdict.action, verdict.counted, verdict.stops_run) == (
        "release",
        False,
        True,
    )


def test_the_launch_step_leaves_a_guard_refused_line_waiting(tmp_path: Path) -> None:
    lab = _Lab(tmp_path)
    lab.send(lab.plan("run-1"), (76, GUARD_LINE))

    assert lab.row()["state"] == "released"
    assert lab.row()["attempts"] == 0
    lab.now += timedelta(seconds=600)
    assert lab.plan("run-2").take == ("q-a",)


def _said(
    *rows: tuple[str, str], claimed_at: datetime | None = None
) -> tuple[frozenset[str], dict[str, tuple[datetime, str]]]:
    """The handler's answer for one lane's rows, each a stamp's second past T0 and its cells."""
    request = ModelRefusedStartsRequest(
        rows=tuple(
            ("q-a", f"2026-12-30T05:00:{second}Z", cells) for second, cells in rows
        ),
        claim_at={"q-a": claimed_at} if claimed_at else {},
    )
    answer = HandlerRefusedStarts().handle(request)
    return answer.unclaimed, answer.host_state


TURNED_AWAY = f"outcome=failed | {REFUSED_TEXT}"


@pytest.mark.parametrize(
    ("status_second", "given_back"),
    [("10", True), ("20", False), ("30", False)],
    ids=["an-older-status-row", "the-same-second", "a-newer-one"],
)
def test_only_an_older_status_row_leaves_the_terminal_the_last_word(
    status_second: str, given_back: bool
) -> None:
    unclaimed, host_state = _said(
        (status_second, "status=no-host | exit=75"), ("20", TURNED_AWAY)
    )

    assert ("q-a" in unclaimed) is given_back
    assert (host_state["q-a"][1] == "start-refused") is given_back


def test_a_claim_of_the_same_second_is_the_refused_one() -> None:
    unclaimed, _ = _said(("20", TURNED_AWAY), claimed_at=T0 + timedelta(seconds=20))

    assert unclaimed == {"q-a"}


def test_rows_read_newest_first_still_answer_the_newest_refusal() -> None:
    _, host_state = _said(("40", TURNED_AWAY), ("20", TURNED_AWAY))

    assert host_state["q-a"][0] == T0 + timedelta(seconds=40)
