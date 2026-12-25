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

from omnimarket.nodes.node_lab_fill_temporal_effect import (
    runtime_lane_queue_fill as fill,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers import lane_queue
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.handler_queue_empty_endings import (
    HandlerQueueEmptyEndings,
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


def test_empty_endings_raw_rows_replay_of_two_days_stops_one_delivering_job_at_most() -> (
    None
):
    """Every job that starts from the judged time on, asked with the rows of the 36 hours before it. The rows carry no
    criterion text, so every job of a ticket quotes the same lines, made from the ticket's label list.

    The reader's rule that an earlier job of the asking name has unknown lines is not replayed here: the packed rows
    number their lanes and hold no briefs. It has its own case above."""
    raw = RECORDED.read_bytes()
    # The bytes as they were recorded, plus the final newline the repository asks of a file.
    assert hashlib.sha256(raw.removesuffix(b"\n")).hexdigest() == RECORDED_SHA256
    recorded = json.loads(raw)
    judged_from = datetime.fromisoformat(recorded["judged_from"])
    handler = HandlerQueueEmptyEndings()
    stopped: list[bool] = []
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
        for start, claim in enumerate(packed):
            at = datetime.fromisoformat(claim[0])
            if claim[1] != "C" or at < judged_from:
                continue
            labels = tuple(x.strip() for x in claim[3].split(",") if x.strip())
            if known is None and not labels:
                continue
            before = [
                row
                for row, packed_row in zip(rows, packed, strict=True)
                if at - LOOKBACK <= datetime.fromisoformat(packed_row[0]) < at
            ]
            request = ModelEmptyEndingsRequest(
                ticket=f"OMN-{ticket}",
                labels=labels,
                criteria=quoted,
                continues=("omnimarket#1",) if claim[4] else (),
                endings=fill._job_endings(before, lambda _lane, quoted=quoted: quoted),
                in_a_row=2,
            )
            if handler.handle(request).refusal:
                stopped.append(_delivered(packed, start))
    assert len(stopped) >= 50
    assert sum(stopped) <= 1, (len(stopped), sum(stopped))
