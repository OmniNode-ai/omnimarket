# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A second lane for one pull request is leased by that pull request, not by its ticket (OMN-24049).

A second lane accepts a change another lane wrote. While it waited for the ticket's one lease, it started late. A line
declares itself with ``second-lane-pr=<repo>#<n>`` on a line of its own; every other line keeps one lane per ticket.
"""

from __future__ import annotations

import contextlib
import io
import json
from collections.abc import Callable, Collection
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from omnimarket.nodes.node_floor_fill_orchestrator.handlers.handler_floor_fill_work_queue import (
    STATE_REFUSED,
    HandlerFloorFillWorkQueue,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.store import (
    InMemoryFloorStateStore,
)
from omnimarket.nodes.node_lab_fill_temporal_effect import runtime_lane_queue_fill
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers import (
    gone_pr,
    lane_queue,
    queue_intake,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.handler_queue_places import (
    HandlerQueuePlaces,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_pr_holders import (
    ModelPrHolder,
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


def _queue(*lines: str) -> HandlerFloorFillWorkQueue:
    queue = HandlerFloorFillWorkQueue(
        store=InMemoryFloorStateStore(), now=lambda: T0, lease_ttl_seconds=600
    )
    queue.enqueue_documents(lane_queue.read_lines("".join(lines)))
    return queue


def _plan(
    *lines: str,
    busy_tickets: Collection[str] = (),
    busy_prs: Collection[str] = (),
) -> tuple[str, ...]:
    return _plan_of(_queue(*lines), busy_tickets, busy_prs).take


def _plan_of(
    queue: HandlerFloorFillWorkQueue,
    busy_tickets: Collection[str] = (),
    busy_prs: Collection[str] = (),
) -> lane_queue.ModelLaneQueuePlan:
    # Each of these pull requests has a live second lane.
    holders = {pr: ModelPrHolder(seconds=("q-live",)) for pr in busy_prs}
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
        pr_holders=holders,
        places=HandlerQueuePlaces(),
    )


def test_a_second_lane_is_leased_while_another_lane_holds_its_ticket() -> None:
    assert _plan(_second("q-2", "omnimarket#7"), busy_tickets={"OMN-1"}) == ("q-2",)


def test_a_second_lane_is_held_while_a_live_second_lane_claims_its_pull_request() -> (
    None
):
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


def test_a_line_continuing_the_pull_request_leaves_its_second_lane_free() -> None:
    author = _line(
        "q-author",
        _BRIEF.format(n="a") + "\\ncontinues-pr=omnimarket#7",
        "omnimarket#7",
    )
    assert _plan(author, _second("q-2", "omnimarket#7")) == ("q-author", "q-2")


def test_every_other_line_keeps_one_lane_per_ticket() -> None:
    ordinary = _line("q-o", _BRIEF.format(n="o"))
    assert _plan(ordinary, busy_tickets={"OMN-1"}) == ()
    assert _plan(_second("q-2", "omnimarket#7"), ordinary) == ("q-2",)


def test_a_cell_quoted_inside_a_sentence_declares_no_second_lane() -> None:
    quoted = _line(
        "q-o", _BRIEF.format(n="o") + "\\nthe cell second-lane-pr=omnimarket#7 is new"
    )
    assert _plan(quoted, busy_tickets={"OMN-1"}) == ()


#: An example a brief shows in a fenced block, as a file or a ticket is quoted.
_FENCED = "\\n".join(("```", "second-lane-pr=omnimarket#7", "```"))


def test_a_fenced_example_of_the_cell_declares_no_second_lane() -> None:
    """The intake keeps such a line with any pr cell, so a plan that read the example would lease it beside its ticket."""
    fenced = _line("q-o", _BRIEF.format(n="o") + "\\n" + _FENCED)
    assert not [
        each
        for each in queue_intake.intake_problems(
            "OMN-1", "-", _FENCED.replace("\\n", "\n")
        )
        if "second-lane-pr" in each
    ]
    assert _plan(fenced, busy_tickets={"OMN-1"}) == ()
    # Such a line does not wait for the pull request its example names either.
    assert _plan(fenced, busy_prs={"omnimarket#7"}) == ("q-o",)


_CELL = "second-lane-pr=omnimarket#7"


@pytest.mark.parametrize(
    ("brief", "declares"),
    [
        (("```yaml", _CELL, "```"), False),
        (("~~~", _CELL, "~~~"), False),
        (("  ```", _CELL, "  ```"), False),
        # The other mark does not close a block.
        (("```", "~~~", _CELL, "```"), False),
        (("```", "~~~", "~~~", _CELL, "```"), False),
        (("```", "~~~", "```", _CELL), True),
        # What follows a closed block is the brief's own again.
        (("```", "example", "```", _CELL), True),
        (("~~~", "example", "~~~", _CELL), True),
        (("one", _CELL, "two"), True),
    ],
    ids=[
        "named",
        "tilde",
        "indented",
        "nested",
        "nested-pair",
        "nested-open",
        "after",
        "after-tilde",
        "between",
    ],
)
def test_only_the_lines_outside_a_fenced_block_declare(
    brief: tuple[str, ...], declares: bool
) -> None:
    found = gone_pr.second_lane_prs("\n".join(brief))
    assert found == (("omnimarket#7",) if declares else ())


def test_an_indented_cell_declares_a_second_lane() -> None:
    brief = _BRIEF.format(n="o") + "\\n  second-lane-pr=omnimarket#7  "
    assert _plan(_line("q-o", brief, "omnimarket#7"), busy_tickets={"OMN-1"}) == (
        "q-o",
    )


@pytest.mark.parametrize(
    ("first", "waits"),
    [
        pytest.param(
            _line("q-first", _BRIEF.format(n="a"), "omnimarket#7"),
            _line("q-next", _BRIEF.format(n="b"), "omnimarket#7").replace(
                "OMN-1", "OMN-2"
            ),
            id="its-pull-request-under-another-ticket",
        ),
        pytest.param(
            _second("q-first", "omnimarket#7"),
            _second("q-next", "omnimarket#7"),
            id="its-pull-request-a-second-lane",
        ),
        pytest.param(
            _second("q-first", "omnimarket#7"),
            _line("q-next", _BRIEF.format(n="b")),
            id="its-ticket",
        ),
    ],
)
@pytest.mark.parametrize(
    "held_by",
    [
        "resumed-lease",
        "another-run-lease",
        "send-with-no-answer",
        "line-in-flight",
        "same-plan",
    ],
)
def test_a_leased_or_sent_line_holds_its_ticket_and_its_pull_request(
    first: str, waits: str, held_by: str
) -> None:
    """The plan reads what a line holds in three places: a lease this run resumes, a line another run holds or has sent
    and whose lane has not claimed yet, and a line this same plan took."""
    if held_by == "same-plan":
        assert _plan(first, waits) == ("q-first",)
        return
    queue = _queue(first)
    if held_by == "resumed-lease":
        assert _plan_of(queue).take == ("q-first",)
    else:
        assert queue.lease("q-first", "old-run")
        if held_by != "another-run-lease":
            assert queue.mark_started("q-first", "old-run")
        if held_by == "line-in-flight":
            assert queue.complete("q-first", "old-run")
    queue.enqueue_documents(lane_queue.read_lines(waits))
    resumed = ("q-first",) if held_by == "resumed-lease" else ()
    assert _plan_of(queue).take == resumed


def test_a_waiting_p0_line_says_which_of_the_two_holds_it() -> None:
    def p0(line: str) -> str:
        return line.replace("fix ", "priority: P0\\nfix ", 1)

    second = p0(_second("q-2", "omnimarket#7"))
    plan = _plan_of(_queue(second), busy_prs={"omnimarket#7"})
    assert plan.take == ()
    assert [(u.lane, u.reason) for u in plan.p0_unplaced] == [
        (
            "q-2",
            "not taken: a live lane or line holds its pull request (q-live on omnimarket#7)",
        )
    ]
    ordinary = p0(_line("q-o", _BRIEF.format(n="o") + "\\n" + _FENCED))
    plan = _plan_of(_queue(ordinary), busy_tickets={"OMN-1"})
    assert [(u.lane, u.reason) for u in plan.p0_unplaced] == [
        ("q-o", "not taken: another lane or line holds its ticket, or took its lease")
    ]


def test_a_line_whose_text_no_longer_parses_still_gets_a_reason() -> None:
    queue = _queue(_second("q-2", "omnimarket#7"))
    queue.put_document("q-2", "not a queue line")
    reason = HandlerQueuePlaces().not_taken(
        queue,
        "q-2",
        refused=STATE_REFUSED,
        unsettled=(),
        held_draft=(),
        full=False,
        room=6,
        now=T0,
    )
    assert reason == (
        "not taken: another lane or line holds its ticket, or took its lease"
    )


def test_the_declared_pull_request_must_be_the_pr_cell() -> None:
    brief = "do it\nsecond-lane-pr=omnimarket#7"
    refused = queue_intake.intake_problems("OMN-1", "-", brief)
    assert [each for each in refused if "second-lane-pr" in each] == [
        "the brief declares second-lane-pr=omnimarket#7 but the pr cell is -; fix: put omnimarket#7 in the pr cell, so "
        "the runner writes the pr= cell of the CLAIM, by which the next second lane of it is held"
    ]
    kept = queue_intake.intake_problems("OMN-1", "omnimarket#7", brief)
    assert not any("second-lane-pr" in each for each in kept)


def _holders(*places: list[str]) -> dict[str, ModelPrHolder]:
    request = runtime_lane_queue_fill.ModelPrHoldersRequest(
        starts=(T0,),
        digests={
            T0: {"claims": [("q-author", T0.isoformat(), True, p) for p in places]}
        },
        alive_since=T0,
    )
    return dict(runtime_lane_queue_fill.read_pr_holders(request).holders)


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
    assert set(_holders(place)) == {"omnimarket#7", "omnimarket#9"}


@pytest.mark.parametrize("cell", ["", " | pr=-", " | pr=none"])
def test_a_running_lane_that_names_no_pull_request_holds_none(cell: str) -> None:
    row = {
        "row_type": "CLAIM",
        "row_lane": "q-author",
        "raw_row": f"2026-12-14T19:00:00Z | CLAIM | lane=q-author | ticket=OMN-1 | host=h1 | run=r1{cell}",
    }
    place = runtime_lane_queue_fill._digest([row], "host=")["claims"][0][3]
    claim = runtime_lane_queue_fill.ModelOpenClaim(
        lane="q-author",
        at=T0,
        **dict(zip(("host", "run", "ticket", "pr"), place, strict=True)),
    )
    unread = runtime_lane_queue_fill.ModelOpenClaim(
        lane="q-other", at=T0, host="h1", run="r2", ticket="OMN-2"
    )
    assert (claim.host, claim.run, claim.ticket, unread.pr) == ("h1", "r1", "OMN-1", "")
    assert _holders(place, ["h1", "r2", "OMN-2", ""]) == {}


def test_a_claim_that_names_no_place_is_kept_with_empty_cells_and_no_remote_lane(
    tmp_path: Path,
) -> None:
    config = {
        **runtime_lane_queue_fill.load_queue_config(str(tmp_path))["lane_rows"],
        "window_seconds": 3600,
    }
    # A lane of this machine writes neither host= nor run=, and the marker of a remote lane is not in its row.
    here = _ledger_row("CLAIM", "q-here", T0, "actor=claude:opus:lane")
    digest = runtime_lane_queue_fill._digest([here], config["remote_lane_cell"])
    assert digest["claims"][0][2:] == [False, ["", "", "", ""]]
    named = _ledger_row(
        "CLAIM", "q-here", T0, "ticket=OMN-1 | host=h1 | run=r1 | pr=omnimarket#7"
    )
    environ = {config["command_env"]: _reader(tmp_path, [named], truncated=False)}
    lanes = runtime_lane_queue_fill.lane_rows(
        config, T0, T0 + timedelta(minutes=30), environ
    )
    assert "q-here" in lanes.claimed
    assert (lanes.open_claims, lanes.remote_claims) == ((), ())


def test_an_hour_kept_before_the_pull_request_was_read_is_read_again(
    tmp_path: Path,
) -> None:
    """Dev keeps each closed hour in layout 10, whose claims carry host, run and ticket only."""
    config = {
        **runtime_lane_queue_fill.load_queue_config(str(tmp_path))["lane_rows"],
        "window_seconds": 3600,
    }
    until = T0 + timedelta(hours=1, minutes=30)
    rows = _claim_rows(T0 + timedelta(minutes=5), "OmniNode-ai/omnimarket#7")
    # Each slot is asked for its own rows; this reader answers every one of them with the one claim.
    environ = {config["command_env"]: _reader(tmp_path, rows, truncated=False)}
    kept = HandlerFloorFillWorkQueue(
        store=InMemoryFloorStateStore(), now=lambda: T0, lease_ttl_seconds=600
    )
    runtime_lane_queue_fill.lane_rows(config, T0, until, environ, cache=kept)
    hour = runtime_lane_queue_fill._window_key(T0)
    digest = json.loads(kept.document(hour) or "")
    assert digest["claims"][0][3] == ["h1", "r1", "OMN-1", "OmniNode-ai/omnimarket#7"]
    digest["shape"] = 10
    digest["claims"][0][3].pop()
    kept.put_document(hour, json.dumps(digest))
    lanes = runtime_lane_queue_fill.lane_rows(config, T0, until, environ, cache=kept)
    assert set(lanes.pr_holders) == {"omnimarket#7"}
    assert [claim.pr for claim in lanes.remote_claims] == ["OmniNode-ai/omnimarket#7"]


# The cases below go through the two callers of the plan, the queue-plan verb and the fill pass, from ledger rows: a
# caller that drops busy_prs, or a row read that drops pr=, turns them red.

#: The lane whose CLAIM holds a pull request below: itself a second lane of it.
_CLAIMANT = "q-live"
_CLAIMANT_LINE = _second(_CLAIMANT, "omnimarket#7").rstrip("\n")

_SentBy = Callable[
    [Path, str, list[dict[str, str]], Collection[str], datetime], set[str]
]


def _claim_rows(at: datetime, pr: str) -> list[dict[str, str]]:
    cells = f"ticket=OMN-1 | host=h1 | run=r1 | actor=script:onex-remote-lane | pr={pr}"
    return [_ledger_row("CLAIM", _CLAIMANT, at, cells)]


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
    queue.put_document(_CLAIMANT, _CLAIMANT_LINE)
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
            self.rows_config, since, until, self.environ, cache=self.queue
        )


def _by_fill_pass(
    tmp_path: Path,
    queue_text: str,
    rows: list[dict[str, str]],
    in_flight: Collection[str],
    now: datetime,
) -> set[str]:
    lab = _RowsPass(tmp_path, queue_text)
    lab.queue.put_document(_CLAIMANT, _CLAIMANT_LINE)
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
        rows.append(_ledger_row("TERMINAL", _CLAIMANT, ended_at, "outcome=done"))
    assert sent_by(tmp_path, _TWO_SECONDS, rows, (), at) == {"q-same", "q-other"}


@_CALLERS
def test_an_author_line_in_flight_leaves_the_second_lane_free(
    tmp_path: Path, sent_by: _SentBy, now: datetime | None
) -> None:
    at = now or datetime.now(UTC)
    author = _line(
        "q-author",
        _BRIEF.format(n="a") + "\\ncontinues-pr=omnimarket#7",
        "omnimarket#7",
    )
    queue_text = author + _TWO_SECONDS
    assert sent_by(tmp_path, queue_text, [], ("q-author",), at) == {"q-same", "q-other"}
