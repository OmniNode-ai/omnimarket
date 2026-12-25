# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The empty-endings rule over the raw closing rows of a job (OMN-28209).

A job often writes two closing rows: the lane's own, with ``rsd-check=``, and the runner's, without it. Every row goes
through ``_job_endings`` and the handler, in one pass of the fill.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta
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
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.handler_queue_empty_endings import (
    HandlerQueueEmptyEndings,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.sent_criteria import (
    SENT_PREFIX,
    note_sent,
    sent_block,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_empty_endings import (
    ModelEmptyEndingsRequest,
)
from tests.nodes.node_lab_fill_temporal_effect import (
    test_refuse_after_two_empty as ex,
)

pytestmark = pytest.mark.unit

Rows = list[dict[str, str]]


def _closing(lane: str, hours_ago: float, *cells: str) -> dict[str, str]:
    """One more closing row of a job, holding ``cells``."""
    raw = " | ".join(
        (ex._at(hours_ago), "TERMINAL", f"lane={lane}", f"ticket={ex.TICKET}", *cells)
    )
    return {"row_type": "TERMINAL", "row_lane": lane, "raw_row": raw}


def _lane_then_runner(lane: str, hours_ago: float) -> Rows:
    """The lane's own row says NO-CHANGE; the runner's later row says done and names no check."""
    return [*ex._job(lane, hours_ago), _closing(lane, hours_ago - 0.1, "outcome=done")]


def _runner_then_lane(lane: str, hours_ago: float) -> Rows:
    return [
        *ex._job(lane, hours_ago, check=""),
        _closing(lane, hours_ago - 0.1, "outcome=done", "rsd-check=NO-CHANGE"),
    ]


def _refused(run: ex._Run) -> bool:
    return run.placed == [] and run.outcome == "empty-endings"


def _three(*proves: str) -> str:
    """A brief quoting three criteria, naming ``proves`` or, with none, no labels at all."""
    quoted = "".join(
        f"> - [ ] {label}: a -- falsifier: `t`\n" for label in ("AC1", "AC2", "AC3")
    )
    said = f"proves: {', '.join(proves)}" if proves else "kind: analysis"
    return f"## Task\nfix a\nticket-criteria: {ex.TICKET}\n{quoted}{said}"


@pytest.mark.parametrize("job", [_lane_then_runner, _runner_then_lane])
def test_empty_endings_raw_rows_a_row_without_the_check_cell_hides_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, job: Any
) -> None:
    assert _refused(ex._Run(monkeypatch, tmp_path, job("q-old1", 3) + job("q-old2", 2)))


@pytest.mark.parametrize(
    "cells",
    [
        ("outcome=done", "rsd-check=READY"),
        ("outcome=handed-off",),
        ("outcome=partial", "rsd-check=NO-CHANGE"),
    ],
)
def test_empty_endings_raw_rows_another_check_or_outcome_in_a_later_row_sends(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, cells: tuple[str, ...]
) -> None:
    rows = [*ex.TWO_EMPTY, _closing("q-old2", 1.9, *cells)]
    assert ex._Run(monkeypatch, tmp_path, rows).sent


def test_empty_endings_raw_rows_two_closing_rows_are_one_job(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rows = [
        *ex._job("q-old2", 2),
        _closing("q-old2", 1.9, "outcome=done", "rsd-check=NO-CHANGE"),
    ]
    assert ex._Run(monkeypatch, tmp_path, rows).sent


def test_empty_endings_raw_rows_one_lane_name_claimed_twice_is_two_jobs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rows = ex._job("q-old2", 3) + ex._job("q-old2", 2)
    assert _refused(ex._Run(monkeypatch, tmp_path, rows))


@pytest.mark.parametrize(
    ("checks", "refused"),
    [
        (("NO-CHANGE", "READY", "READY"), False),
        (("READY", "NO-CHANGE", "NO-CHANGE"), True),
    ],
    ids=["oldest-empty-sent", "newest-two-empty-refused"],
)
def test_empty_endings_raw_rows_the_newest_jobs_are_judged(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    checks: tuple[str, ...],
    refused: bool,
) -> None:
    lanes = ("q-old1", "q-old2", "q-old3")
    rows = [
        row
        for lane, hours, check in zip(lanes, (4, 3, 2), checks, strict=True)
        for row in ex._job(lane, hours, check=check)
    ]
    earlier = {lane: ex._brief("AC1") for lane in lanes}
    run = ex._Run(monkeypatch, tmp_path, rows, earlier=earlier)
    assert _refused(run) if refused else run.sent


def test_empty_endings_raw_rows_an_earlier_job_of_the_asking_name_sends(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rows = ex._job("q-old1", 3) + ex._job("q-a", 2)
    run = ex._Run(monkeypatch, tmp_path, rows, earlier={"q-old1": ex._brief("AC1")})
    assert run.sent


@pytest.mark.parametrize(
    ("delivers", "refused"),
    [("AC1", False), ("", True), ("AC1,AC2,AC3", True)],
    ids=["one-of-three", "named-none", "all-three"],
)
def test_empty_endings_raw_rows_a_line_without_labels_needs_the_whole_ticket(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, delivers: str, refused: bool
) -> None:
    rows = ex._job("q-old1", 3, delivers=delivers) + ex._job(
        "q-old2", 2, delivers=delivers
    )
    earlier = {lane: _three() for lane in ("q-old1", "q-old2")}
    run = ex._Run(monkeypatch, tmp_path, rows, brief=_three(), earlier=earlier)
    assert _refused(run) if refused else run.sent


@pytest.mark.parametrize("through", ["cell", "brief"])
def test_empty_endings_raw_rows_a_line_that_continues_a_request_is_sent_unread(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, through: str
) -> None:
    """Asked of the reader itself: intake holds a brief's ``continues-pr=`` to the pr cell, so only the fill's own later
    edit of a brief can leave the cell empty."""
    run = ex._Run(monkeypatch, tmp_path)
    asked = fill.empty_endings_reader(
        run.config, run.environ, lambda: run.clock[0], run.queue
    )
    assert asked is not None
    line = lane_queue.ModelLaneQueueLine(
        lane="q-a",
        ticket=ex.TICKET,
        repo="omnimarket",
        host="lab",
        pr="-",
        brief=ex._brief("AC1"),
        model="sonnet",
    )
    # The control: the same line with no request is refused.
    assert asked(line, ex.NO_DEADLINE)
    run.ledger.queries.clear()
    change = (
        {"pr": "omnimarket#5"}
        if through == "cell"
        else {"brief": f"{line.brief}\ncontinues-pr=omnimarket#5"}
    )
    assert asked(line.model_copy(update=change), ex.NO_DEADLINE) is None
    assert run.ledger.queries == []


def _plain(ac1: str = "a") -> str:
    """A brief quoting its criteria without a checkbox."""
    return ex._brief("AC1", ac1=ac1).replace("> - [ ] ", "> ")


@pytest.mark.parametrize(
    ("asked", "refused"), [("a", True), ("changed", False)], ids=["same", "changed"]
)
def test_empty_endings_raw_rows_a_criterion_quoted_without_a_checkbox_is_read(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, asked: str, refused: bool
) -> None:
    earlier = {lane: _plain() for lane in ("q-old1", "q-old2")}
    run = ex._Run(monkeypatch, tmp_path, brief=_plain(asked), earlier=earlier)
    assert _refused(run) if refused else run.sent


def test_empty_endings_raw_rows_a_later_quoted_note_does_not_hide_a_changed_line(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def noted(ac1: str) -> str:
        return ex._brief("AC1", ac1=ac1).replace("\nproves:", "\n> AC1: read\nproves:")

    earlier = {lane: noted("a") for lane in ("q-old1", "q-old2")}
    run = ex._Run(monkeypatch, tmp_path, brief=noted("changed"), earlier=earlier)
    assert run.sent


def _block(brief: str) -> str:
    return fill._quoted_block(ex.TICKET, brief)


KEEP = timedelta(seconds=int(str(ex.SETTING["lookback_seconds"])))


def _with_notes(
    monkeypatch: pytest.MonkeyPatch, *notes: tuple[str, str, float]
) -> None:
    """The queue of the next run already holds ``notes``: a lane, its brief and the hours ago it was sent."""
    build = ex.HandlerFloorFillWorkQueue

    def noted(**kwargs: Any) -> HandlerFloorFillWorkQueue:
        queue = build(**kwargs)
        for lane, brief, hours_ago in notes:
            at = ex.NOW - timedelta(hours=hours_ago)
            note_sent(queue, lane, _block(brief), at, KEEP)
        return queue

    monkeypatch.setattr(ex, "HandlerFloorFillWorkQueue", noted)


# A job of ``ex._job(lane, hours)`` claimed half an hour before ``hours``.
SAME = ex._brief("AC1")
CHANGED = ex._brief("AC1", ac1="changed")


@pytest.mark.parametrize(
    ("first", "notes"),
    [
        ("q-old1", [("q-a", SAME, 2.6)]),
        ("q-a", [("q-a", SAME, 4.6), ("q-a", SAME, 2.6)]),
    ],
    ids=["once", "twice"],
)
def test_empty_endings_raw_rows_an_own_name_noted_before_its_claim_counts(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    first: str,
    notes: list[tuple[str, str, float]],
) -> None:
    _with_notes(monkeypatch, *notes)
    rows = ex._job(first, 4) + ex._job("q-a", 2)
    earlier = {"q-old1": SAME}
    assert _refused(ex._Run(monkeypatch, tmp_path, rows, earlier=earlier))


@pytest.mark.parametrize(
    "notes",
    [
        [("q-a", SAME, 2.6), ("q-a", CHANGED, 1)],
        [("q-a", CHANGED, 2.6)],
        [("q-a", SAME, 1)],
        [],
    ],
    ids=["changed-since", "ran-changed", "noted-after-the-claim", "never-noted"],
)
def test_empty_endings_raw_rows_an_own_name_in_doubt_sends(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    notes: list[tuple[str, str, float]],
) -> None:
    _with_notes(monkeypatch, *notes)
    rows = ex._job("q-old1", 3) + ex._job("q-a", 2)
    assert ex._Run(monkeypatch, tmp_path, rows, earlier={"q-old1": SAME}).sent


def test_empty_endings_raw_rows_the_notes_of_another_name_outrank_its_stored_brief(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Both stored briefs equal the asking line's; one of the names ran another block.
    _with_notes(monkeypatch, ("q-old2", CHANGED, 2.6))
    assert ex._Run(monkeypatch, tmp_path).sent


@pytest.mark.parametrize(
    "stored", ["not json", '[["2026-12-24T00:00:00", "block"]]', '{"a": 1}']
)
def test_empty_endings_raw_rows_unreadable_notes_send(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, stored: str
) -> None:
    build = ex.HandlerFloorFillWorkQueue

    def unreadable(**kwargs: Any) -> HandlerFloorFillWorkQueue:
        queue = build(**kwargs)
        queue.put_document(SENT_PREFIX + "q-old2", stored)
        return queue

    monkeypatch.setattr(ex, "HandlerFloorFillWorkQueue", unreadable)
    assert ex._Run(monkeypatch, tmp_path).sent


@pytest.mark.parametrize(
    "brief",
    [SAME, f"{SAME}\ncontinues-pr=omnimarket#5"],
    ids=["no-empty-job-yet", "continues-a-pull-request"],
)
def test_empty_endings_raw_rows_every_line_asked_about_is_noted(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, brief: str
) -> None:
    run = ex._Run(monkeypatch, tmp_path, [])
    asked = fill.empty_endings_reader(
        run.config, run.environ, lambda: run.clock[0], run.queue
    )
    assert asked is not None
    line = lane_queue.ModelLaneQueueLine(
        lane="q-new",
        ticket=ex.TICKET,
        repo="omnimarket",
        host="lab",
        pr="-",
        brief=brief,
        model="sonnet",
    )
    assert asked(line, ex.NO_DEADLINE) is None
    assert sent_block(run.queue, "q-new", ex.NOW) == _block(brief)
    # The pass itself noted the line it sent.
    assert sent_block(run.queue, "q-a", ex.NOW) == _block(ex._brief("AC1"))


def test_empty_endings_raw_rows_a_note_that_cannot_be_written_sends(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def refused(*_: Any) -> None:
        raise RuntimeError("queue-document-contended")

    monkeypatch.setattr(fill, "note_sent", refused)
    assert ex._Run(monkeypatch, tmp_path).sent


def test_empty_endings_raw_rows_with_the_setting_absent_nothing_is_noted(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    run = ex._Run(monkeypatch, tmp_path, setting=None)
    assert run.sent
    assert run.queue.document(SENT_PREFIX + "q-a") is None


def test_empty_endings_raw_rows_notes_past_the_lookback_are_dropped_but_the_newest() -> (
    None
):
    queue = HandlerFloorFillWorkQueue(
        store=InMemoryFloorStateStore(), now=lambda: ex.NOW, lease_ttl_seconds=600
    )
    old, older = ex.NOW - KEEP * 2, ex.NOW - KEEP * 3
    note_sent(queue, "q-a", "first", older, KEEP)
    note_sent(queue, "q-a", "second", old, KEEP)
    note_sent(queue, "q-a", "third", ex.NOW, KEEP)
    assert sent_block(queue, "q-a", older) is None
    # The block the name still ran with when the look-back began.
    held = json.loads(queue.document(SENT_PREFIX + "q-a") or "[]")
    assert [block for _, block in held] == ["second", "third"]


RECORDED = Path(__file__).with_name("ledger_rows_2026_12_23_and_24.json")
RECORDED_SHA256 = "f93153631fccc19be0d08acff1ba6c7b2dc6d342368188870d6dbbaea5382743"
LOOKBACK = timedelta(hours=36)


def _ledger_rows(ticket: int, packed: list[list[Any]]) -> list[dict[str, str]]:
    """The packed rows of one ticket as the ledger read answers them."""
    rows: list[dict[str, str]] = []
    for row in packed:
        at, kind, number = row[0], row[1], row[2]
        row_type = "CLAIM" if kind == "C" else "TERMINAL"
        cells = [at, row_type, f"lane=job-{number}", f"ticket=OMN-{ticket}"]
        if kind == "C":
            named = (("delivers", row[3]),)
        else:
            named = (("outcome", row[3]), ("rsd-check", row[4]))
        cells += [f"{key}={value}" for key, value in named if value]
        rows.append(
            {
                "row_type": row_type,
                "row_lane": f"job-{number}",
                "raw_row": " | ".join(cells),
            }
        )
    return rows


def _delivered(packed: list[list[Any]], start: int) -> bool:
    """Whether the job claimed at ``packed[start]`` wrote a closing row that names a pull request."""
    number = packed[start][2]
    for row in packed[start + 1 :]:
        if row[2] != number:
            continue
        if row[1] == "C":
            break
        if row[5]:
            return True
    return False


Stopped = dict[tuple[int, int], tuple[bool, bool]]


def _replay(*, noted: bool) -> Stopped:
    """The jobs stopped, by ticket and place: whether each delivered, and whether its own name ended one of the two
    newest jobs it was judged on."""
    raw = RECORDED.read_bytes()
    # The bytes as they were recorded, plus the final newline the repository asks of a file.
    assert hashlib.sha256(raw.removesuffix(b"\n")).hexdigest() == RECORDED_SHA256
    recorded = json.loads(raw)
    judged_from = datetime.fromisoformat(recorded["judged_from"])
    handler = HandlerQueueEmptyEndings()
    stopped: Stopped = {}
    for entry in recorded["tickets"]:
        ticket, known = entry["ticket"], entry["criteria"]
        packed = sorted(entry["rows"], key=lambda r: (r[0], r[1] != "C"))
        rows = _ledger_rows(ticket, packed)
        labelled = {
            label
            for row in packed
            if row[1] == "C"
            for label in row[3].split(",")
            if label
        }
        quoted = "\n".join(
            f"> - [ ] {label.strip()}: unchanged"
            for label in sorted(labelled if known is None else known)
        )
        # Lane numbers are a ticket's own, so each ticket has its own queue.
        queue = HandlerFloorFillWorkQueue(
            store=InMemoryFloorStateStore(), now=lambda: ex.NOW, lease_ttl_seconds=600
        )
        for start, claim in enumerate(packed):
            if claim[1] != "C":
                continue
            at = datetime.fromisoformat(claim[0])
            asking = f"job-{claim[2]}"
            if noted:
                note_sent(queue, asking, quoted, at, LOOKBACK)
            labels = tuple(x.strip() for x in claim[3].split(",") if x.strip())
            if at < judged_from or (known is None and not labels):
                continue
            before = [
                row
                for row, packed_row in zip(rows, packed, strict=True)
                if at - LOOKBACK <= datetime.fromisoformat(packed_row[0]) < at
            ]

            def brief_of(
                lane: str,
                claimed_at: datetime | None,
                queue: HandlerFloorFillWorkQueue = queue,
                asking: str = asking,
                quoted: str = quoted,
            ) -> str | None:
                if noted:
                    return sent_block(queue, lane, claimed_at) if claimed_at else None
                return None if lane == asking else quoted

            endings = fill._job_endings(before, brief_of)
            request = ModelEmptyEndingsRequest(
                ticket=f"OMN-{ticket}",
                labels=labels,
                criteria=quoted,
                continues=("omnimarket#1",) if claim[4] else (),
                endings=endings,
                in_a_row=2,
            )
            if handler.handle(request).refusal:
                stopped[(ticket, start)] = (
                    _delivered(packed, start),
                    asking in {ending.lane for ending in endings[:2]},
                )
    return stopped


def test_empty_endings_raw_rows_replay_of_two_days_stops_one_delivering_job_at_most() -> (
    None
):
    """Every job that starts from the judged time on, asked with the rows of the 36 hours before it, after every claim
    of the pack is noted under its lane. The rows carry no criterion text, so every job of a ticket quotes the same
    lines, made from the ticket's label list: the replay takes the lines as unchanged."""
    stopped = _replay(noted=True)
    delivered = sum(each for each, _ in stopped.values())
    assert len(stopped) >= 50
    assert delivered <= 1, (len(stopped), delivered)


def test_empty_endings_raw_rows_replay_without_notes_loses_only_reused_names() -> None:
    with_notes, without = _replay(noted=True), _replay(noted=False)
    lost = set(with_notes) - set(without)
    assert set(without) < set(with_notes), (len(with_notes), len(without))
    assert all(with_notes[job][1] for job in lost)
