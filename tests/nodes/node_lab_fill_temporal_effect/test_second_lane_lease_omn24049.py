# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A second lane for one pull request is leased by that pull request, not by its ticket (OMN-24049).

A second lane accepts a change another lane wrote. While it waited for the ticket's one lease, it started late. A line
declares itself with ``second-lane-pr=<repo>#<n>`` on a line of its own; every other line keeps one lane per ticket.
"""

from __future__ import annotations

import contextlib
import io
from collections.abc import Callable, Collection
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from omnimarket.nodes.node_floor_fill_orchestrator.handlers.handler_floor_fill_work_queue import (
    HandlerFloorFillWorkQueue,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.store import (
    InMemoryFloorStateStore,
)
from omnimarket.nodes.node_lab_fill_temporal_effect import runtime_lane_queue_fill
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers import (
    lane_queue,
    queue_intake,
)
from tests.nodes.node_lab_fill_temporal_effect.test_lane_queue_fill import (
    _ledger_row,
    _reader,
    _run,
)
from tests.nodes.node_lane_fill_tick_effect.test_fill_tick_rows_limit_fence_omn19998 import (
    T0 as TICK_T0,
)
from tests.nodes.node_lane_fill_tick_effect.test_fill_tick_rows_limit_fence_omn19998 import (
    _limits,
    _Pass,
)

pytestmark = pytest.mark.unit

T0 = datetime(2026, 12, 14, 20, 0, tzinfo=UTC)
_BRIEF = "fix {n}\\nticket-criteria: OMN-1\\n> AC1: c -- falsifier: f\\nproves: AC1"
_SECOND = _BRIEF + "\\nsecond-lane-pr={pr}"


def _line(lane: str, brief: str, pr: str = "-") -> str:
    return f"{lane}\tOMN-1\tomnimarket\tlab\t{pr}\t{brief}\tsonnet\n"


def _second(lane: str, pr: str) -> str:
    return _line(lane, _SECOND.format(n=lane, pr=pr), pr)


def _plan(
    *lines: str,
    busy_tickets: Collection[str] = (),
    busy_prs: Collection[str] = (),
) -> tuple[str, ...]:
    queue = HandlerFloorFillWorkQueue(
        store=InMemoryFloorStateStore(), now=lambda: T0, lease_ttl_seconds=600
    )
    queue.enqueue_documents(lane_queue.read_lines("".join(lines)))
    kwargs = {"busy_prs": busy_prs} if busy_prs else {}
    return lane_queue.plan_tick(
        queue,
        placer="run-1",
        room=6,
        claimed=set(),
        now=T0,
        bounds=lane_queue.ModelLaneQueueBounds(
            shortfall_percent=25,
            max_parallel=2,
            max_attempts=3,
            max_stop_answers_in_a_row=3,
            pool_host="lab",
            settle_seconds=900,
            claim_grace_seconds=900,
            claim_lookback_seconds=10800,
            max_restarts=1,
        ),
        busy_tickets=busy_tickets,
        **kwargs,
    ).take


def test_a_second_lane_is_leased_while_another_lane_holds_its_ticket() -> None:
    assert _plan(_second("q-2", "omnimarket#7"), busy_tickets={"OMN-1"}) == ("q-2",)


def test_a_second_lane_is_held_while_a_live_lane_claims_its_pull_request() -> None:
    assert (
        _plan(
            _second("q-2", "omnimarket#7"),
            busy_tickets={"OMN-1"},
            busy_prs={"omnimarket#7"},
        )
        == ()
    )


def test_a_live_claim_of_another_pull_request_does_not_hold_it() -> None:
    assert _plan(
        _second("q-2", "omnimarket#7"),
        busy_tickets={"OMN-1"},
        busy_prs={"omnimarket#8"},
    ) == ("q-2",)


def test_two_second_lanes_of_one_pull_request_are_never_both_taken() -> None:
    assert _plan(_second("q-a", "omnimarket#7"), _second("q-b", "omnimarket#7")) == (
        "q-a",
    )


def test_a_line_continuing_the_pull_request_holds_its_second_lane() -> None:
    author = _line(
        "q-author",
        _BRIEF.format(n="a") + "\\ncontinues-pr=omnimarket#7",
        "omnimarket#7",
    )
    assert _plan(author, _second("q-2", "omnimarket#7")) == ("q-author",)


def test_every_other_line_keeps_one_lane_per_ticket() -> None:
    ordinary = _line("q-o", _BRIEF.format(n="o"))
    assert _plan(ordinary, busy_tickets={"OMN-1"}) == ()
    assert _plan(_second("q-2", "omnimarket#7"), ordinary) == ("q-2",)


def test_a_cell_quoted_inside_a_sentence_declares_no_second_lane() -> None:
    quoted = _line(
        "q-o", _BRIEF.format(n="o") + "\\nthe cell second-lane-pr=omnimarket#7 is new"
    )
    assert _plan(quoted, busy_tickets={"OMN-1"}) == ()


def test_the_declared_pull_request_must_be_the_pr_cell() -> None:
    brief = "do it\nsecond-lane-pr=omnimarket#7"
    refused = queue_intake.intake_problems("OMN-1", "-", brief)
    assert any("second-lane-pr=omnimarket#7" in each for each in refused)
    kept = queue_intake.intake_problems("OMN-1", "omnimarket#7", brief)
    assert not any("second-lane-pr" in each for each in kept)


def test_a_running_lane_claim_carries_its_pull_request() -> None:
    rows = [
        {
            "row_type": "CLAIM",
            "row_lane": "q-author",
            "raw_row": "2026-12-14T19:00:00Z | CLAIM | lane=q-author | ticket=OMN-1 | host=h1 | run=r1 "
            "| pr=OmniNode-ai/omnimarket#7,omnimarket#9 | host=h1",
        }
    ]
    place = runtime_lane_queue_fill._digest(rows, "host=")["claims"][0][3]
    claim = runtime_lane_queue_fill.ModelOpenClaim(
        lane="q-author",
        at=T0,
        host=place[0],
        run=place[1],
        ticket=place[2],
        pr=place[3],
    )
    lanes = runtime_lane_queue_fill.ModelLaneRows(
        claimed=frozenset({"q-author"}),
        running=frozenset({"q-author"}),
        open_claims=(claim,),
    )
    assert runtime_lane_queue_fill.running_prs(lanes) == {
        "omnimarket#7",
        "omnimarket#9",
    }


# The cases below go through the two callers of the plan, the queue-plan verb and the fill pass, from ledger rows: a
# caller that drops busy_prs, or a row read that drops pr=, turns them red.

_SentBy = Callable[
    [Path, str, list[dict[str, str]], Collection[str], datetime], set[str]
]


def _claim_rows(at: datetime, pr: str) -> list[dict[str, str]]:
    cells = f"ticket=OMN-1 | host=h1 | run=r1 | actor=script:onex-remote-lane | pr={pr}"
    return [_ledger_row("CLAIM", "q-author", at, cells)]


def _sent_before(
    store: InMemoryFloorStateStore, lanes: Collection[str], at: datetime
) -> None:
    """Another run placed ``lanes`` at ``at`` and no lane of theirs has claimed yet: the lines are in flight."""
    queue = HandlerFloorFillWorkQueue(
        store=store, now=lambda: at, lease_ttl_seconds=600
    )
    for lane in lanes:
        assert queue.lease(lane, "old-run")
        assert queue.complete(lane, "old-run")


def _by_queue_plan(
    tmp_path: Path,
    queue_text: str,
    rows: list[dict[str, str]],
    in_flight: Collection[str],
    now: datetime,
) -> set[str]:
    store = InMemoryFloorStateStore()
    queue = HandlerFloorFillWorkQueue(
        store=store, now=lambda: now, lease_ttl_seconds=600
    )
    queue.enqueue_documents(lane_queue.read_lines(queue_text))
    queue.put_document(
        runtime_lane_queue_fill.SETTINGS_KEY,
        lane_queue.ModelLaneQueueSettings(
            max_running_lanes=6,
            runner="/runner.py",
            place_flags=("--parent", "p"),
            secret_folder="/folder",
            secret_names=(),
        ).model_dump_json(),
    )
    _sent_before(store, in_flight, now - timedelta(minutes=5))
    config = runtime_lane_queue_fill.load_queue_config(str(tmp_path))
    environ = {
        config["lane_rows"]["command_env"]: _reader(tmp_path, rows, truncated=False),
        runtime_lane_queue_fill.ENV_STEP_KEY: "run-1/plan",
    }
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        assert (
            _run(["queue-plan", "--registry-root", str(tmp_path)], store, environ) == 0
        )
    return set(
        lane_queue.ModelLaneQueuePlan.model_validate_json(output.getvalue()).take
    )


class _RowsPass(_Pass):
    """The fill pass harness, reading its lanes from ledger rows instead of its ready-made lane list."""

    def __init__(self, tmp_path: Path, queue_text: str) -> None:
        super().__init__(tmp_path, queue_text)
        config = runtime_lane_queue_fill.load_queue_config(str(self.state))
        self.rows_config = config["lane_rows"]

    def _read_lanes(
        self, since: datetime, until: datetime, /
    ) -> runtime_lane_queue_fill.ModelLaneRows:
        return runtime_lane_queue_fill.lane_rows(
            self.rows_config, since, until, self.environ
        )


def _by_fill_pass(
    tmp_path: Path,
    queue_text: str,
    rows: list[dict[str, str]],
    in_flight: Collection[str],
    now: datetime,
) -> set[str]:
    lab = _RowsPass(tmp_path, queue_text)
    _sent_before(lab.store, in_flight, now - timedelta(minutes=5))
    lab.environ[lab.rows_config["command_env"]] = _reader(
        tmp_path, rows, truncated=False
    )
    assert lab.run(_limits({"max_parallel": 4})) == 0
    return set(lab.sent)


_CALLERS = pytest.mark.parametrize(
    ("sent_by", "now"),
    [
        pytest.param(_by_queue_plan, None, id="queue-plan"),
        pytest.param(_by_fill_pass, TICK_T0, id="fill-pass"),
    ],
)
#: Two second lanes of the ticket the author's lane holds: one for its pull request, one for another.
_TWO_SECONDS = _second("q-same", "omnimarket#7") + _second("q-other", "omnimarket#8")


@_CALLERS
def test_a_running_claim_row_holds_the_second_lane_of_its_pull_request_only(
    tmp_path: Path, sent_by: _SentBy, now: datetime | None
) -> None:
    at = now or datetime.now(UTC)
    rows = _claim_rows(at - timedelta(minutes=30), "OmniNode-ai/omnimarket#7")
    assert sent_by(tmp_path, _TWO_SECONDS, rows, (), at) == {"q-other"}


@_CALLERS
@pytest.mark.parametrize("ended_by", ["terminal", "age"])
def test_an_ended_lane_no_longer_holds_its_pull_request(
    tmp_path: Path, sent_by: _SentBy, now: datetime | None, ended_by: str
) -> None:
    """A lane ends by its TERMINAL, or by a CLAIM older than a lane's life that no TERMINAL followed."""
    at = now or datetime.now(UTC)
    age = timedelta(minutes=30) if ended_by == "terminal" else timedelta(minutes=150)
    rows = _claim_rows(at - age, "OmniNode-ai/omnimarket#7")
    if ended_by == "terminal":
        ended_at = at - timedelta(minutes=10)
        rows.append(_ledger_row("TERMINAL", "q-author", ended_at, "outcome=done"))
    assert sent_by(tmp_path, _TWO_SECONDS, rows, (), at) == {"q-same", "q-other"}


@_CALLERS
def test_a_line_in_flight_holds_the_second_lane_of_its_pull_request(
    tmp_path: Path, sent_by: _SentBy, now: datetime | None
) -> None:
    at = now or datetime.now(UTC)
    author = _line(
        "q-author",
        _BRIEF.format(n="a") + "\\ncontinues-pr=omnimarket#7",
        "omnimarket#7",
    )
    queue_text = author + _TWO_SECONDS
    assert sent_by(tmp_path, queue_text, [], ("q-author",), at) == {"q-other"}
