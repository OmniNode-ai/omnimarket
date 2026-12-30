# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One writer per pull request, whatever ticket each worker comes under (OMN-28580).

Recorded on 26 December for omnimarket#9141: the landing controller's fix worker claimed it at 16:11:30Z under its
umbrella ticket, and a queued repair worker claimed it at 16:17:50Z under the ticket of its title.
"""

from __future__ import annotations

import io
from contextlib import redirect_stdout
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from omnimarket.models.lane_settlement import ModelOpenClaim
from omnimarket.nodes.node_floor_fill_orchestrator.handlers.handler_floor_fill_work_queue import (
    HandlerFloorFillWorkQueue,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.store import (
    InMemoryFloorStateStore,
)
from omnimarket.nodes.node_lab_fill_temporal_effect import runtime_lane_queue_fill
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers import lane_queue
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.handler_pr_holders import (
    HandlerPrHolders,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.placement_verdict import (
    ModelResendRuling,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_pr_holders import (
    ModelPrHolder,
    ModelPrHoldersRequest,
)
from tests.nodes.node_lab_fill_temporal_effect.test_lane_queue_fill import (
    _ledger_row,
    _reader,
    _run,
)

pytestmark = pytest.mark.unit

PR = "omnimarket#9141"
CLAIMED_AT = datetime(2026, 12, 26, 16, 11, 30, tzinfo=UTC)
QUEUED_AT = datetime(2026, 12, 26, 16, 17, 50, tzinfo=UTC)
_BRIEF = "fix it\\nticket-criteria: OMN-26961\\n> AC1: c -- falsifier: f\\nproves: AC1"
#: The controller's own CLAIM: no remote-lane marker and no run id.
_CONTROLLER = (
    "ticket=OMN-19998 | actor=script:landing-controller | pr=omnimarket#9141 | "
    "relay=landing-controller | host=a-host"
)


def _line(
    lane: str, brief: str = _BRIEF, pr: str = PR, ticket: str = "OMN-26961"
) -> str:
    return f"{lane}\t{ticket}\tomnimarket\tlab\t{pr}\t{brief}\tsonnet\n"


def _second(lane: str) -> str:
    return _line(lane, f"{_BRIEF}\\nsecond-lane-pr={PR}")


def _reading_second(lane: str) -> str:
    return _line(lane, f"kind: analysis\\n{_BRIEF}\\nsecond-lane-pr={PR}")


def _claim(
    lane: str = "landing-L71165",
    cells: str = _CONTROLLER,
    at: datetime = CLAIMED_AT,
) -> dict[str, str]:
    return _ledger_row("CLAIM", lane, at, cells)


def _queue(
    store: InMemoryFloorStateStore, *lines: str, now: datetime = QUEUED_AT
) -> HandlerFloorFillWorkQueue:
    queue = HandlerFloorFillWorkQueue(
        store=store, now=lambda: now, lease_ttl_seconds=600
    )
    if lines:
        queue.enqueue_documents(lane_queue.read_lines("".join(lines)))
    return queue


def _rows_config(tmp_path: Path) -> dict[str, object]:
    return dict(runtime_lane_queue_fill.load_queue_config(str(tmp_path))["lane_rows"])


def _lanes(
    tmp_path: Path,
    queue: HandlerFloorFillWorkQueue,
    rows: list[dict[str, str]],
    now: datetime = QUEUED_AT,
) -> runtime_lane_queue_fill.ModelLaneRows:
    config = _rows_config(tmp_path)
    environ = {str(config["command_env"]): _reader(tmp_path, rows, truncated=False)}
    return runtime_lane_queue_fill.lane_rows(
        config, now - timedelta(hours=3), now, environ, cache=queue
    )


def _bounds(tmp_path: Path) -> lane_queue.ModelLaneQueueBounds:
    return lane_queue.ModelLaneQueueBounds.model_validate(
        {
            **runtime_lane_queue_fill.load_queue_config(str(tmp_path))["bounds"],
            "max_parallel": 2,
        }
    )


def _plan(
    tmp_path: Path,
    rows: list[dict[str, str]],
    *lines: str,
    stored: str = "",
    now: datetime = QUEUED_AT,
) -> lane_queue.ModelLaneQueuePlan:
    """The plan over ``lines``; ``stored`` is the finished line of a lane that claims in ``rows``."""
    store = InMemoryFloorStateStore()
    queue = _queue(store, *lines, now=now)
    if stored:
        lane = stored.split("\t", 1)[0]
        queue.put_document(lane, stored.rstrip("\n"))
    lanes = _lanes(tmp_path, queue, rows, now)
    return lane_queue.plan_tick(
        queue,
        placer="run-1",
        room=6,
        claimed=lanes.claimed,
        now=now,
        bounds=_bounds(tmp_path),
        pr_holders=lanes.pr_holders,
        places=runtime_lane_queue_fill.HandlerQueuePlaces(),
    )


def test_live_writer_holds_the_line(tmp_path: Path) -> None:
    """The recorded rows, through the queue-plan verb: the queued repair worker is not leased."""
    now = datetime.now(UTC)
    store = InMemoryFloorStateStore()
    queue = _queue(store, _line("q-pr-omnimarket-9141-1dbbdb10"), now=now)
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
    rows = [_claim(at=now - timedelta(minutes=6))]
    config = _rows_config(tmp_path)
    environ = {
        str(config["command_env"]): _reader(tmp_path, rows, truncated=False),
        runtime_lane_queue_fill.ENV_STEP_KEY: "run-1/plan",
    }
    output = io.StringIO()
    with redirect_stdout(output):
        assert (
            _run(["queue-plan", "--registry-root", str(tmp_path)], store, environ) == 0
        )
    plan = lane_queue.ModelLaneQueuePlan.model_validate_json(output.getvalue())
    assert plan.take == ()
    assert plan.pr_held == {
        "q-pr-omnimarket-9141-1dbbdb10": f"{PR} held by landing-L71165"
    }
    assert "landing-L71165" in str(
        (queue.row("q-pr-omnimarket-9141-1dbbdb10") or {}).get("reason")
    )


@pytest.mark.parametrize(
    ("rows", "stored"),
    [
        pytest.param(
            [
                _claim(),
                _ledger_row(
                    "TERMINAL",
                    "landing-L71165",
                    CLAIMED_AT + timedelta(minutes=12),
                    "outcome=handed-off",
                ),
            ],
            "",
            id="ended",
        ),
        pytest.param(
            [_claim(cells=_CONTROLLER.replace("#9141", "#9142"))],
            "",
            id="another-pull-request",
        ),
        pytest.param(
            [_claim(cells=_CONTROLLER.replace("omnimarket#", "omnibase_core#"))],
            "",
            id="same-number-elsewhere",
        ),
        pytest.param(
            [_claim("q-reader", "ticket=OMN-1 | cites-pr=omnimarket#9141")],
            "",
            id="cites-only",
        ),
        pytest.param(
            [_claim("q-reader", "ticket=OMN-1 | pr=omnimarket#9141")],
            _line("q-reader", f"kind: analysis\\n{_BRIEF}"),
            id="read-only-lane",
        ),
        pytest.param(
            [_claim(at=QUEUED_AT - timedelta(hours=2, minutes=5))],
            "",
            id="older-than-a-lane",
        ),
    ],
)
def test_only_a_live_writer_holds(
    tmp_path: Path, rows: list[dict[str, str]], stored: str
) -> None:
    line = _line("q-next")
    live = tmp_path / "live"
    live.mkdir()
    assert _plan(live, [_claim()], line).take == ()
    assert _plan(tmp_path, rows, line, stored=stored).take == ("q-next",)


def test_second_reader_beside_the_author(tmp_path: Path) -> None:
    author = [_claim("q-author", "ticket=OMN-1 | pr=omnimarket#9141")]
    first = _second("q-reader")
    for name in ("a", "b", "c", "d"):
        (tmp_path / name).mkdir()
    assert _plan(tmp_path / "a", author, _second("q-next")).take == ("q-next",)
    reader = [*author, _claim("q-reader", "ticket=OMN-2 | pr=omnimarket#9141")]
    held = _plan(tmp_path / "b", reader, _second("q-next"), stored=first)
    assert held.take == ()
    assert held.pr_held == {"q-next": f"{PR} held by q-reader"}
    # An ordinary line waits for the author and for the second lane alike.
    assert _plan(tmp_path / "c", author, _line("q-next")).take == ()
    only_reader = [_claim("q-reader", "ticket=OMN-2 | pr=omnimarket#9141")]
    assert _plan(tmp_path / "d", only_reader, _line("q-next"), stored=first).take == ()


def test_checked_again_before_the_start(tmp_path: Path) -> None:
    store = InMemoryFloorStateStore()
    queue = _queue(store, _line("q-repair"))
    config = runtime_lane_queue_fill.load_queue_config(str(tmp_path))
    bounds = lane_queue.ModelLaneQueueBounds.model_validate(
        {**config["bounds"], "max_parallel": 1}
    )
    plan = lane_queue.plan_tick(
        queue,
        placer="run-1",
        room=6,
        claimed=set(),
        now=QUEUED_AT,
        bounds=bounds,
        places=runtime_lane_queue_fill.HandlerQueuePlaces(),
    )
    assert plan.take == ("q-repair",)

    # The controller claims between the plan and the start.
    environ = {
        str(config["lane_rows"]["command_env"]): _reader(
            tmp_path, [_claim()], truncated=False
        )
    }
    started: list[str] = []
    launched = lane_queue.launch_tick(
        plan,
        queue,
        lambda line: started.append(line.lane) or (0, "PLACED"),
        bounds,
        start_by=QUEUED_AT + timedelta(minutes=5),
        now=lambda: QUEUED_AT,
        resend=runtime_lane_queue_fill.start_guard(
            config, queue, environ, lambda: QUEUED_AT
        ),
    )
    assert started == []
    row = queue.row("q-repair") or {}
    assert row["state"] == "released"
    assert "q-repair" in queue.pending()
    assert int(row.get("attempts", 0)) == 0
    assert "landing-L71165" in row["reason"]
    assert PR in launched.placements[0].reason


def test_second_reader_beside_the_author_that_only_reads(
    tmp_path: Path,
) -> None:
    reading = [_claim("q-reader", "ticket=OMN-2 | pr=omnimarket#9141")]
    stored = _reading_second("q-reader")
    for name in ("a", "b", "c", "d"):
        (tmp_path / name).mkdir()
    for name, line in (("a", _second("q-next")), ("b", _reading_second("q-next"))):
        held = _plan(tmp_path / name, reading, line, stored=stored)
        assert held.take == ()
        assert held.pr_held == {"q-next": f"{PR} held by q-reader"}
    assert _plan(tmp_path / "c", reading, _line("q-next"), stored=stored).take == (
        "q-next",
    )
    # A read-only second reader waits for a second lane that writes.
    writing = _plan(
        tmp_path / "d", reading, _reading_second("q-next"), stored=_second("q-reader")
    )
    assert writing.take == ()


def test_a_lanes_own_claim_does_not_hold_its_line(tmp_path: Path) -> None:
    store = InMemoryFloorStateStore()
    queue = _queue(store, _line("q-repair"))
    holders = {PR: ModelPrHolder(writers=("q-repair",))}
    plan = lane_queue.plan_tick(
        queue,
        placer="run-1",
        room=6,
        claimed=set(),
        now=QUEUED_AT,
        bounds=_bounds(tmp_path),
        pr_holders=holders,
        places=runtime_lane_queue_fill.HandlerQueuePlaces(),
    )
    assert plan.take == ("q-repair",)


@pytest.mark.parametrize(
    "line",
    [
        pytest.param(_line("q-a"), id="writer"),
        pytest.param(_second("q-a"), id="second-reader"),
        pytest.param(_reading_second("q-a"), id="read-only-second-reader"),
    ],
)
def test_checked_again_before_the_start_for_writers_and_second_readers(
    line: str,
) -> None:
    queued = lane_queue.parse_line(line.rstrip("\n"))
    places = runtime_lane_queue_fill.HandlerQueuePlaces()
    held = {PR: ModelPrHolder(seconds=("q-live",))}
    ruled = places.start_guard(lambda: held)(queued, QUEUED_AT)
    assert ruled is not None
    assert ruled.outcome == "held-claim"
    assert ruled.reason == f"{places.held_pr}: held by q-live on {PR}"
    assert places.start_guard(dict)(queued, QUEUED_AT) is None
    # A line nobody holds is asked the next question before its start.
    later = ModelResendRuling(outcome="refused-resend", reason="blocked")
    assert places.start_guard(dict, lambda *_: later)(queued, QUEUED_AT) == later


def test_checked_again_before_the_start_waits_when_claims_are_unread() -> None:
    def unread() -> dict[str, ModelPrHolder]:
        raise OSError("ledger away")

    places = runtime_lane_queue_fill.HandlerQueuePlaces()
    guard = places.start_guard(unread)
    ruled = guard(lane_queue.parse_line(_line("q-a").rstrip("\n")), QUEUED_AT)
    assert ruled is not None
    assert ruled.reason == (
        "not started: the claims could not be read before the start: "
        "OSError: ledger away"
    )
    # A line that names no pull request needs no read.
    assert (
        guard(lane_queue.parse_line(_line("q-b", pr="-").rstrip("\n")), QUEUED_AT)
        is None
    )


def test_a_second_reader_in_flight_holds_the_next_one_and_no_writer(
    tmp_path: Path,
) -> None:
    for name, after, taken in (
        ("second", _second("q-next"), ("q-first",)),
        (
            "writer",
            _line("q-next", _BRIEF.replace("26961", "9"), ticket="OMN-9"),
            ("q-first", "q-next"),
        ),
    ):
        store = InMemoryFloorStateStore()
        queue = _queue(store, _reading_second("q-first"), after)
        plan = lane_queue.plan_tick(
            queue,
            placer="run-1",
            room=6,
            claimed=set(),
            now=QUEUED_AT,
            bounds=_bounds(tmp_path),
            places=runtime_lane_queue_fill.HandlerQueuePlaces(),
        )
        assert plan.take == taken, name


@pytest.mark.parametrize(
    "rows",
    [
        pytest.param(
            [_claim(cells=_CONTROLLER.replace("omnimarket#", "Org/OmniMarket#"))],
            id="another-spelling",
        ),
        pytest.param(
            [
                _ledger_row(
                    "TERMINAL",
                    "landing-L71165",
                    CLAIMED_AT - timedelta(minutes=5),
                    "outcome=done",
                ),
                _claim(),
            ],
            id="claimed-again-after-it-ended",
        ),
    ],
)
def test_live_writer_holds_the_line_however_it_is_spelled_or_claimed(
    tmp_path: Path, rows: list[dict[str, str]]
) -> None:
    assert _plan(tmp_path, rows, _line("q-next")).take == ()


def test_a_claim_with_an_unreadable_stamp_still_holds() -> None:
    held = HandlerPrHolders().handle(
        ModelPrHoldersRequest(
            starts=(CLAIMED_AT,),
            digests={
                CLAIMED_AT: {
                    "claims": [["q-a", "unread", False, ["", "", "OMN-1", PR]]]
                }
            },
            alive_since=CLAIMED_AT,
        )
    )
    assert held.holders[PR].writers == ("q-a",)


def test_only_a_running_lane_holds_a_ticket_and_only_ticket_cells_name_one() -> None:
    claims = [
        ModelOpenClaim(
            lane=lane,
            at=CLAIMED_AT,
            host="h1",
            run="r",
            ticket=ticket,
            pr="",
        )
        for lane, ticket in (("q-run", f"OMN-1,{PR}"), ("q-gone", "OMN-2"))
    ]
    places = runtime_lane_queue_fill.HandlerQueuePlaces()
    assert places.running_holders(claims, {"q-run"}) == {"OMN-1": "q-run"}


def test_live_writer_holds_the_line_of_its_ticket_in_the_queue_plan_verb(
    tmp_path: Path,
) -> None:
    now = datetime.now(UTC)
    store = InMemoryFloorStateStore()
    queue = _queue(store, _line("q-next", pr="-"), now=now)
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
    cells = "ticket=OMN-26961 | host=h1 | run=rlane-q-other-1"
    config = _rows_config(tmp_path)
    row = _claim(
        "q-other",
        f"{cells} | {config['remote_lane_cell']}h1",
        at=now - timedelta(minutes=6),
    )
    environ = {
        str(config["command_env"]): _reader(tmp_path, [row], truncated=False),
        runtime_lane_queue_fill.ENV_STEP_KEY: "run-1/plan",
    }
    output = io.StringIO()
    with redirect_stdout(output):
        assert (
            _run(["queue-plan", "--registry-root", str(tmp_path)], store, environ) == 0
        )
    assert (
        lane_queue.ModelLaneQueuePlan.model_validate_json(output.getvalue()).take == ()
    )


def test_an_ended_claim_is_neither_open_nor_read_as_a_crash(tmp_path: Path) -> None:
    marker = _rows_config(tmp_path)["remote_lane_cell"]
    claim = _claim("q-a", f"ticket=OMN-1 | host=h1 | run=r1 | {marker}h1")
    ended = _ledger_row(
        "TERMINAL", "q-a", CLAIMED_AT + timedelta(minutes=1), "outcome=done"
    )
    for name in ("open", "ended"):
        (tmp_path / name).mkdir()
    queue = _queue(InMemoryFloorStateStore())
    running = _lanes(tmp_path / "open", queue, [claim])
    assert [each.lane for each in running.open_claims] == ["q-a"]
    queue = _queue(InMemoryFloorStateStore())
    lanes = _lanes(tmp_path / "ended", queue, [claim, ended])
    assert lanes.open_claims == ()
    assert lanes.crashed == frozenset()
