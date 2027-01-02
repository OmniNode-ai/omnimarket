# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A writer that ends READY gets one reading line for its draft, with no words asking for it (OMN-27838).

Every case runs the real ``queue-plan`` verb over a stand-in ledger that honours the query's kinds, term and lanes.
The rows are the recorded case with its names replaced: a claim with ``delivers=`` and no work kind, and the ending
that carries ``pr=``, ``head=`` and ``rsd-check=READY``.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from omnimarket.handlers.overlay_store.store_in_memory import InMemoryOverlayStore
from omnimarket.models.lane_settlement import ModelLaneSettlement
from omnimarket.nodes.node_lab_fill_temporal_effect import (
    runtime_lane_queue_fill as fill,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers import lane_queue
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_lane_queue_limits import (
    ModelLaneQueueLimits,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_second_reader import (
    ModelSecondReaderLimits,
)
from omnimarket.nodes.node_lab_placement_compute.handlers.handler_lab_pool_place import (
    HandlerLabPoolPlace,
)
from omnimarket.nodes.node_lane_fill_tick_effect import runtime_fill_tick
from tests.helpers.operating_limits import FILL_POD_LIMITS
from tests.nodes.node_lab_fill_temporal_effect import (
    test_second_reader_lines_omn27838 as harness,
)
from tests.nodes.node_lane_fill_tick_effect import (
    test_test_run_line_places_omn28167 as pool,
)

pytestmark = pytest.mark.unit

PR = harness.PR
ASK = harness.ASK
STEM = harness.LANE_STEM
WRITER = "q-writer"

# Given a term and a stamp, a read of that term that covers the stamp's second is too large at every page size.
_READER = r"""
import json, sys
rows = json.load(open(sys.argv[1]))
query = json.loads(sys.stdin.read())
with open(sys.argv[1] + ".queries", "a") as log:
    log.write(json.dumps(query) + "\n")
def stamp(row):
    return row["raw_row"].partition(" | ")[0]
if len(sys.argv) > 3 and query.get("term") == sys.argv[2] and query["since"] <= sys.argv[3] <= query["until"]:
    sys.stderr.write("answer of 2 bytes against the bound of 1 bytes\n")
    sys.exit(1)
lanes = query.get("lanes")
hidden_stamp = sys.argv[3] if len(sys.argv) > 3 and query.get("term") == sys.argv[2] else None
kept = [
    r for r in rows
    if r["row_type"] in query["kinds"]
    and query.get("term", "") in r["raw_row"]
    and (not lanes or r["row_lane"] in lanes)
    and query["since"] <= stamp(r) <= query["until"]
    and stamp(r) != hidden_stamp
]
print(json.dumps({"status": "ok", "truncated": False, "rows": kept}))
"""


@pytest.fixture(autouse=True)
def _reader(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(harness, "_READER", _READER)
    _limits(monkeypatch, 4)


def _limits(monkeypatch: pytest.MonkeyPatch, most: int) -> None:
    monkeypatch.setattr(
        fill,
        "read_second_reader_limits",
        lambda *_a, **_k: ModelSecondReaderLimits(
            lookback_seconds=172800, max_lines_per_pass=most
        ),
    )


class _Case(harness._Draft):
    """The recorded case: the writer's claim and its READY ending, and nothing that asks in words."""

    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self.rows = [self.claim(), self.ending()]

    def claim(
        self,
        lane: str = WRITER,
        cells: str = "ticket=OMN-1 | delivers=AC1,AC2,AC3",
        hours: int = 3,
        text: str = "remote lane",
    ) -> dict[str, str]:
        return self.row("CLAIM", lane, f"{cells} | pr={PR} | run=r-1", text, hours)

    def ending(
        self,
        lane: str = WRITER,
        result: str = "rsd-check=READY",
        head: str | None = None,
        hours: int = 2,
        text: str = "PR left as draft",
        ticket: str = "OMN-1",
    ) -> dict[str, str]:
        head = self.head if head is None else head
        cells = f"ticket={ticket} | outcome=done | pr={PR} | head={head} | {result}"
        return self.row("TERMINAL", lane, cells, text, hours)

    def name(self) -> str:
        return f"{STEM}{self.head[:8]}-v"


def test_the_recorded_case_gets_one_line(tmp_path: Path) -> None:
    case = _Case(tmp_path)
    assert case.plan() == [case.name()]
    brief = case.cells(case.name())[5]
    assert "proves: AC1" in brief
    stored = case.queue().document(case.name())
    case.rows.append(case.ending(hours=1))
    assert case.plan() == [case.name()]
    assert case.queue().document(case.name()) == stored


@pytest.mark.parametrize(
    "result",
    [
        "rsd-handover=READY",
        "rsd-check=READY | rsd-handover=READY",
    ],
)
def test_either_declared_cell_asks(tmp_path: Path, result: str) -> None:
    case = _Case(tmp_path)
    case.rows = [case.claim(), case.ending(result=result)]
    assert case.plan() == [case.name()]


@pytest.mark.parametrize(
    "result",
    [
        "rsd-check=NOT-READY",
        "rsd-check=CANNOT-CHECK",
        "rsd-check=NO-CHANGE",
        "rsd-check=READY | rsd-handover=NOT-READY",
        "rsd-check=NOT-READY | rsd-handover=READY",
        "rsd-check=READY | rsd-handover=CANNOT-CHECK",
        "rsd-check=READY | rsd-check=",
    ],
)
def test_an_ending_that_is_not_wholly_ready_asks_nothing(
    tmp_path: Path, result: str
) -> None:
    case = _Case(tmp_path)
    case.rows = [case.claim(), case.ending(result=result)]
    assert case.plan() == []


@pytest.mark.parametrize("abbreviated", ["later", "earlier", "neither"])
def test_a_later_not_ready_of_the_head_withdraws(
    tmp_path: Path, abbreviated: str
) -> None:
    case = _Case(tmp_path)
    ready = case.head[:10] if abbreviated == "earlier" else case.head
    refused = case.head[:10] if abbreviated == "later" else case.head
    case.rows = [
        case.claim(),
        case.ending(head=ready, hours=3),
        case.ending("q-other", "rsd-check=NOT-READY", head=refused, hours=1),
    ]
    assert case.plan() == []


def test_a_not_ready_of_another_head_withdraws_nothing(tmp_path: Path) -> None:
    case = _Case(tmp_path)
    case.rows.append(case.ending("q-other", "rsd-check=NOT-READY", "0" * 40, hours=1))
    assert case.plan() == [case.name()]


def test_a_ready_of_an_old_head_asks_nothing(tmp_path: Path) -> None:
    case = _Case(tmp_path)
    case.rows = [case.claim(), case.ending(head="0" * 40)]
    assert case.plan() == []


def test_an_ending_with_no_head_asks_nothing(tmp_path: Path) -> None:
    case = _Case(tmp_path)
    case.rows = [
        case.claim(),
        case.row(
            "TERMINAL", WRITER, f"ticket=OMN-1 | pr={PR} | rsd-check=READY", "", 2
        ),
    ]
    assert case.plan() == []


def _with_history_read(case: _Case) -> list[dict[str, str]]:
    """Two writer claims and an ending of an old head, which brings the writer's history into the read."""
    return [
        case.claim(hours=5),
        case.claim(hours=5, text="second start"),
        case.ending(head="0" * 40, hours=4),
    ]


def test_cells_inside_a_quoted_text_do_not_count(tmp_path: Path) -> None:
    case = _Case(tmp_path)
    case.rows = [
        *_with_history_read(case),
        case.row(
            "TERMINAL",
            WRITER,
            "ticket=OMN-1 | outcome=done",
            f"said 'pr={PR} head={case.head} rsd-check=READY' of another job",
            2,
        ),
    ]
    assert case.plan() == []


def test_a_message_with_ready_cells_and_no_words_asks_nothing(tmp_path: Path) -> None:
    case = _Case(tmp_path)
    case.rows = [
        *_with_history_read(case),
        case.row(
            "MSG",
            WRITER,
            f"ticket=OMN-1 | pr={PR} | head={case.head} | rsd-check=READY",
            "READY, no second reader yet",
            2,
        ),
    ]
    assert case.plan() == []


@pytest.mark.parametrize(
    ("lane", "cells", "asks"),
    [
        (WRITER, "ticket=OMN-1 | work-kind=continuation", True),
        (WRITER, "ticket=OMN-1 | work-kind=review | delivers=AC1", False),
        (WRITER, "ticket=OMN-1 | work-kind=open-ended", False),
        (WRITER, "ticket=OMN-1", False),
        ("reading2-omnimarket-7-abcdef12-v", "ticket=OMN-1 | delivers=AC1", False),
        (
            "reading2-omnimarket-7-abcdef12-v",
            "ticket=OMN-1 | work-kind=continuation",
            False,
        ),
    ],
)
def test_only_a_writers_claim_asks(
    tmp_path: Path, lane: str, cells: str, asks: bool
) -> None:
    case = _Case(tmp_path)
    case.rows = [case.claim(lane, cells), case.ending(lane)]
    assert case.plan() == ([case.name()] if asks else [])


@pytest.mark.parametrize(
    "shape",
    ["no_claim", "claim_outside_window", "claim_already_closed", "other_run", "other"],
)
def test_an_unbound_ending_asks_nothing_and_is_named(
    tmp_path: Path, shape: str, capsys: pytest.CaptureFixture[str]
) -> None:
    case = _Case(tmp_path)
    named = case.claim()["raw_row"].partition(" | ")[0]
    if shape == "no_claim":
        case.rows = [case.ending()]
    elif shape == "claim_outside_window":
        # The named claim is older than the rows read; the newer open claim of the lane is not taken in its place.
        older = case.claim(hours=40)["raw_row"].partition(" | ")[0]
        stamped = f"closes-CLAIM={older} | rsd-check=READY"
        case.rows = [case.claim(), case.ending(result=stamped)]
    elif shape == "claim_already_closed":
        case.rows = [
            case.claim(),
            case.row("TERMINAL", WRITER, "ticket=OMN-1 | outcome=blocked", "", 3),
            case.ending(),
        ]
    elif shape == "other_run":
        stamped = f"closes-CLAIM={named} | run=r-2 | rsd-check=READY"
        case.rows = [case.claim(), case.ending(result=stamped)]
    else:
        stamped = f"closes-CLAIM={named} | rsd-check=READY"
        case.rows = [case.claim(), case.ending(result=stamped, ticket="OMN-2")]
    assert case.plan() == []
    assert f"SECOND-READER-UNREAD {PR}: a READY ending" in capsys.readouterr().err


def test_claim_and_ending_of_one_second_and_a_row_delivered_twice(
    tmp_path: Path,
) -> None:
    case = _Case(tmp_path)
    claim = case.claim(hours=2)
    ending = case.ending()
    stamp = claim["raw_row"].partition(" | ")[0]
    ending["raw_row"] = f"{stamp} | " + ending["raw_row"].partition(" | ")[2]
    case.rows = [ending, claim, dict(ending), dict(claim)]
    assert case.plan() == [case.name()]


@pytest.mark.parametrize("later", ["cannot_check", "ready_and_words"])
def test_cannot_check_withdraws_no_request_in_words(tmp_path: Path, later: str) -> None:
    case = _Case(tmp_path)
    words = case.row(
        "MSG", "q-built", "ticket=OMN-1", f"{PR} head {case.head} {ASK}", 4
    )
    if later == "cannot_check":
        case.rows = [words, case.ending("q-other", "rsd-check=CANNOT-CHECK", hours=1)]
    else:
        case.rows = [case.claim(), words, case.ending()]
    assert case.plan() == [case.name()]
    assert list(case.queue().rows()).count(case.name()) == 1


def test_a_request_in_words_needs_no_claim_and_not_ready_withdraws_it(
    tmp_path: Path,
) -> None:
    case = _Case(tmp_path)
    said = f"Draft, {ASK}."
    case.rows = [case.ending("q-none", "rsd-check=CANNOT-CHECK", text=said)]
    assert case.plan() == [case.name()]


def test_words_on_a_not_ready_ending_ask_nothing(tmp_path: Path) -> None:
    case = _Case(tmp_path)
    case.rows = [case.ending(result="rsd-check=NOT-READY", text=f"Draft, {ASK}.")]
    assert case.plan() == []


def test_a_claim_that_carries_the_words_asks_nothing(tmp_path: Path) -> None:
    case = _Case(tmp_path)
    words = f"{PR} head {case.head} {ASK}"
    # Read the claim without a reader verdict that would independently suppress it.
    cells = f"ticket=OMN-1 | work-kind=review | head={case.head}"
    case.rows = [
        case.claim(cells=cells, text=words),
        case.ending(result="rsd-check=CANNOT-CHECK"),
    ]
    assert case.plan() == []


def test_the_history_read_names_the_lanes(tmp_path: Path) -> None:
    case = _Case(tmp_path)
    assert case.plan() == [case.name()]
    terms = {query.get("term", "") for query in _queries(tmp_path)}
    assert {"head=", "lane="} <= terms


def _queries(root: Path) -> list[dict[str, Any]]:
    log = (root / "rows.json.queries").read_text()
    return [json.loads(line) for line in log.splitlines()]


def test_the_history_read_keeps_its_lanes_when_it_is_read_in_halves(
    tmp_path: Path,
) -> None:
    case = _Case(tmp_path)
    closing = case.row("TERMINAL", WRITER, "ticket=OMN-1 | outcome=blocked", "", 3)
    case.rows = [case.claim(hours=4), closing, case.ending()]
    hidden = closing["raw_row"].partition(" | ")[0]
    reader = (
        f"{sys.executable} {tmp_path / 'reader.py'} {tmp_path / 'rows.json'} "
        f"lane= {hidden}"
    )
    key = fill.load_queue_config(str(tmp_path))["lane_rows"]["command_env"]
    case.plan(**{key: reader})
    history = [query for query in _queries(tmp_path) if query.get("term") == "lane="]
    assert len(history) > 1
    assert all(query.get("lanes") == [WRITER] for query in history)


@pytest.mark.parametrize("term", ["lane=", "head="])
def test_incomplete_history_queues_nothing_and_says_so(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], term: str
) -> None:
    case = _Case(tmp_path)
    closing = case.row("TERMINAL", WRITER, "ticket=OMN-1 | outcome=blocked", "", 3)
    ending = case.ending()
    case.rows = [case.claim(hours=4), closing, ending]
    hidden = (closing if term == "lane=" else ending)["raw_row"].partition(" | ")[0]
    reader = (
        f"{sys.executable} {tmp_path / 'reader.py'} {tmp_path / 'rows.json'} "
        f"{term} {hidden}"
    )
    key = fill.load_queue_config(str(tmp_path))["lane_rows"]["command_env"]
    assert case.plan(**{key: reader}) == []
    assert "history is incomplete" in capsys.readouterr().err


def test_an_accepted_head_is_not_read_again(tmp_path: Path) -> None:
    contract = {
        "delivers": ["AC1"],
        "context": {"ac_binding_provenance": {"d": [harness._binding("lane=q-read")]}},
    }
    case = _Case.__new__(_Case)
    harness._Draft.__init__(case, tmp_path, contract)
    case.rows = [case.claim(), case.ending()]
    assert case.plan() == []


@pytest.mark.parametrize(
    "kind",
    ["empty", "head_missing", "other_lane", "another_pr", "late_claim", "two_verdicts"],
)
def test_unrelated_or_incomplete_rows_do_not_request_a_reader(
    tmp_path: Path, kind: str
) -> None:
    case = _Case(tmp_path)
    if kind == "empty":
        case.rows = []
    elif kind == "head_missing":
        case.rows = [case.claim(), case.ending(head="")]
    elif kind == "other_lane":
        case.rows = [case.claim("q-someone-else"), case.ending()]
    elif kind == "another_pr":
        claim = case.claim()
        claim["raw_row"] = claim["raw_row"].replace(PR, "omnimarket#8")
        case.rows = [claim, case.ending()]
    elif kind == "late_claim":
        case.rows = [case.claim(hours=1), case.ending()]
    else:
        case.rows = [
            case.claim(),
            case.ending(result="rsd-check=READY | rsd-check=NOT-READY"),
        ]
    assert case.plan() == []
    if kind == "empty":
        assert all(q.get("term") != "lane=" for q in _queries(tmp_path))


@pytest.mark.parametrize("length", [6, 41])
def test_bad_head_cannot_bind_a_writer(tmp_path: Path, length: int) -> None:
    case = _Case(tmp_path)
    case.rows = [case.claim(), case.ending(head=(case.head + "0")[:length])]
    assert case.plan() == []


def test_ready_outcome_and_settlement_survive_a_second_plan(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    case = _Case(tmp_path)
    assert case.plan() == [case.name()]
    read = json.loads(capsys.readouterr().out.splitlines()[-1])["second_readers"]
    assert read["eligible"] == read["would_load"] == 1
    assert read["loaded"] == [case.name()]
    assert read["unread"] == read["passed_over"] == []
    assert case.plan() == [case.name()]
    again = json.loads(capsys.readouterr().out.splitlines()[-1])["second_readers"]
    assert again["loaded"] == []
    assert again["passed_over"] == [f"{PR}: already answered at head {case.head}"]


def test_unread_draft_is_not_also_reported_as_over_the_limit(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    case = harness._Draft(tmp_path, {"dod_evidence": []})
    assert case.plan() == []
    read = json.loads(capsys.readouterr().out.splitlines()[-1])["second_readers"]
    assert len(read["unread"]) == 1
    assert read["unread"][0].startswith(f"{PR}: ")
    assert read["passed_over"] == []


def test_error_reading_ready_history_preserves_an_explicit_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    case = _Case(tmp_path)
    case.rows.append(case.ask())
    _more_drafts(case, (8,))
    read = fill._status_rows

    def error(*args: Any, **kwargs: Any) -> Any:
        if len(args) > 5 and args[5] == "lane=":
            raise fill.LaneQueueInputError("history unavailable")
        return read(*args, **kwargs)

    monkeypatch.setattr(fill, "_status_rows", error)
    case.plan()
    assert _lines(case) == [case.name()]
    outcome = json.loads(capsys.readouterr().out.splitlines()[-1])["second_readers"]
    assert outcome["loaded"] == [case.name()]
    assert "ready endings not read: history unavailable" in outcome["unread"]


def test_claim_without_a_preassigned_pr_can_open_its_own_draft(tmp_path: Path) -> None:
    case = _Case(tmp_path)
    case.rows = [
        case.row("CLAIM", WRITER, "ticket=OMN-1 | delivers=AC1", hours=3),
        case.ending(),
    ]
    assert case.plan() == [case.name()]


def _more_drafts(case: _Case, numbers: tuple[int, ...]) -> None:
    for number in numbers:
        pr = f"omnimarket#{number}"
        case.others[pr] = dict(case.facts)
        cells = f"ticket=OMN-1 | pr={pr} | delivers=AC1"
        case.rows.append(case.row("CLAIM", f"q-w{number}", cells, "", 3))
        ending = f"ticket=OMN-1 | pr={pr} | head={case.head} | rsd-check=READY"
        case.rows.append(case.row("TERMINAL", f"q-w{number}", ending, "", 2))


def _lines(case: _Case) -> list[str]:
    return [name for name in case.queue().rows() if name.startswith("reading2-")]


def test_a_pass_stops_at_the_stored_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = _Case(tmp_path)
    _more_drafts(case, (8, 9))
    _limits(monkeypatch, 2)
    case.plan()
    assert len(_lines(case)) == 2


def test_reader_count_requires_the_dry_run_flag() -> None:
    parser = argparse.ArgumentParser()
    fill.add_arguments(parser, "queue-second-readers")
    with pytest.raises(SystemExit) as missing:
        parser.parse_args(["--registry-root", "."])
    assert missing.value.code == 2


def _dry(case: _Case, capsys: pytest.CaptureFixture[str]) -> tuple[str, str]:
    cfg = fill.load_queue_config(str(case.root))["lane_rows"]
    environ = {
        cfg["command_env"]: (
            f"{sys.executable} {case.root / 'reader.py'} {case.root / 'rows.json'}"
        )
    }
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="verb", required=True)
    for verb in fill.VERBS:
        fill.add_arguments(sub.add_parser(verb), verb)
    capsys.readouterr()
    args = parser.parse_args(
        ["queue-second-readers", "--dry-run", "--registry-root", str(case.root)]
    )
    assert fill.run_verb(args, store=case.store, environ=environ) == 0
    return capsys.readouterr()


def _written(case: _Case, monkeypatch: pytest.MonkeyPatch) -> None:
    """The files the plan would have read, with no plan pass before the dry one."""
    with monkeypatch.context() as patched:
        patched.setattr(case, "_run", lambda _argv, _environ: 0)
        case.plan()


@pytest.mark.parametrize(("most", "would"), [(2, 2), (0, 0), (9, 3)])
def test_a_dry_pass_counts_all_and_loads_nothing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    most: int,
    would: int,
) -> None:
    case = _Case(tmp_path)
    _more_drafts(case, (8, 9))
    _written(case, monkeypatch)
    _limits(monkeypatch, most)
    loads: list[Any] = []
    real_load = fill.load_text

    def record_load(*args: Any, **kwargs: Any) -> Any:
        loads.append(args)
        return real_load(*args, **kwargs)

    monkeypatch.setattr(fill, "load_text", record_load)
    before = json.dumps(case.queue().rows(), sort_keys=True, default=str)
    said, _ = _dry(case, capsys)
    assert f"eligible 3, would load {would}" in said
    assert not loads
    assert json.dumps(case.queue().rows(), sort_keys=True, default=str) == before
    for number in (7, 8, 9):
        key = f"{fill.SECOND_READER_PREFIX}omnimarket#{number}@{case.head}"
        assert case.queue().document(key) is None


def test_a_dry_pass_names_an_unbound_ending(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    case = _Case(tmp_path)
    case.rows = [case.ending()]
    _written(case, monkeypatch)
    said, error = _dry(case, capsys)
    assert "eligible 0, would load 0" in said
    assert f"SECOND-READER-UNREAD {PR}: a READY ending" in error
    assert not _lines(case)


def test_a_refused_line_is_counted_apart_from_an_added_one(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    case = _Case(tmp_path)
    _more_drafts(case, (8,))
    real_load = fill.load_text

    def one_refused(config: Any, queue: Any, env: Any, now: Any, text: str) -> Any:
        first, _, rest = text.partition("\n")
        added, _refused = real_load(config, queue, env, now, f"{first}\n")
        _, refused = real_load(config, queue, env, now, "not a line\n")
        assert rest
        return added, refused

    monkeypatch.setattr(fill, "load_text", one_refused)
    case.plan()
    assert "lane-queue SECOND-READER added 1, refused 1" in capsys.readouterr().err


def _reading(
    case: _Case,
    lane: str,
    cells: str = "outcome=done | rsd-check=NO-CHANGE",
    head: str | None = None,
    hours: int = 1,
) -> dict[str, str]:
    """The ending of a lane that read the draft."""
    head = case.head if head is None else head
    said = f"ticket=OMN-1 | {cells} | pr={PR} | head={head}"
    return case.row("TERMINAL", lane, said, "second reading", hours)


@pytest.mark.parametrize(
    ("lane", "asks"),
    [
        ("q-rd1-0605", False),
        ("q-rd9098d-0620", False),
        ("q-rsd-readyasksreader-1400", False),
        ("q-rsd-goaljoinreaderb-1625", False),
        ("q-rsd-capreader2-0955", False),
        # A job that builds a reader is a writer.
        ("q-readercaller27838-1900", True),
        ("q-readerlines27838-0552", True),
    ],
)
def test_a_reader_is_known_without_the_v_ending(
    tmp_path: Path, lane: str, asks: bool
) -> None:
    case = _Case(tmp_path)
    case.rows = [case.claim(lane), case.ending(lane)]
    lines = case.plan()
    assert lines == ([case.name()] if asks else [])


@pytest.mark.parametrize(
    "lane",
    [
        "q-goal-read-0900",
        "q-goal-read2-0900",
        "q-rsd-goalread-0900",
        "q-rsd-goalread2-0900",
        "q-rsd-goalread-0900r3",
        "q-rsd-goalread-0900-r2",
        "q-rqm2-1405",
    ],
)
def test_a_reading_lane_named_read_is_no_writer(tmp_path: Path, lane: str) -> None:
    """Its claim names the draft and carries delivers= and no work kind, as a writer's does."""
    case = _Case(tmp_path)
    case.rows = [case.claim(lane), case.ending(lane)]
    assert case.plan() == []
    refused = "outcome=done | verdict=refused | rsd-check=NO-CHANGE"
    case.rows = [
        case.claim(),
        case.ending(hours=3),
        case.claim(lane, hours=2),
        _reading(case, lane, refused),
    ]
    assert case.plan() == []


@pytest.mark.parametrize("lane", ["q-goal-read-0900", "q-rsd-stateread-1215"])
def test_a_writer_whose_subject_ends_in_read_still_asks(
    tmp_path: Path, lane: str
) -> None:
    """A claim that names no draft opened its own: the name alone does not make it a reading lane."""
    case = _Case(tmp_path)
    opened = case.row("CLAIM", lane, "ticket=OMN-1 | delivers=AC1 | run=r-1", "", 3)
    case.rows = [opened, case.ending(lane)]
    assert case.plan() == [case.name()]


@pytest.mark.parametrize(
    "cells",
    [
        "outcome=done | rsd-check=NO-CHANGE",
        "outcome=done | arm=control | rsd=control",
        "outcome=completed | rsd-check=NO-CHANGE",
        "outcome=refused | rsd-check=NO-CHANGE",
        "outcome=partial | rsd-check=NOT-READY",
        "outcome=partial | rsd-check=READY",
    ],
)
@pytest.mark.parametrize("asked_by", ["ready_ending", "words"])
def test_a_head_a_reader_answered_gets_no_new_reader(
    tmp_path: Path, cells: str, asked_by: str
) -> None:
    case = _Case(tmp_path)
    if asked_by == "words":
        case.rows = [case.ask()]
    case.rows.append(_reading(case, "q-rd7-0605", cells))
    # The writer says it again afterwards: the head is still answered.
    case.rows.append(case.ask(lane="q-again"))
    lines = case.plan()
    assert lines == []


def test_a_review_claim_marks_a_reader_of_any_name(tmp_path: Path) -> None:
    case = _Case(tmp_path)
    case.rows += [
        case.claim("q-check", "ticket=OMN-1 | work-kind=review"),
        _reading(case, "q-check", head=case.head[:10]),
    ]
    lines = case.plan()
    assert lines == []


@pytest.mark.parametrize(
    ("lane", "cells"),
    [
        ("q-rd7-0605", "outcome=blocked | rsd-check=NO-CHANGE"),
        ("q-rd7-0605", "outcome=partial | rsd-check=NO-CHANGE"),
        ("q-rd7-0605", "outcome=died"),
        ("q-rd7-0605", "outcome=done | rsd-check=CANNOT-CHECK"),
        # A writer that found nothing to change is no reader.
        ("q-fix7-0605", "outcome=done | rsd-check=NO-CHANGE"),
    ],
)
def test_an_ending_without_a_readers_verdict_leaves_the_head_asking(
    tmp_path: Path, lane: str, cells: str
) -> None:
    case = _Case(tmp_path)
    case.rows.append(_reading(case, lane, cells))
    lines = case.plan()
    assert lines == [case.name()]


@pytest.mark.parametrize("result", ["NO-CHANGE", "READY"])
def test_a_verdict_on_an_old_head_leaves_the_new_head_asking(
    tmp_path: Path, result: str
) -> None:
    case = _Case(tmp_path)
    cells = f"outcome=done | rsd-check={result}"
    case.rows.append(_reading(case, "q-rd7-0605", cells, head="0" * 40))
    lines = case.plan()
    assert lines == [case.name()]


def test_a_readers_ready_of_an_old_head_keeps_the_writers_request(
    tmp_path: Path,
) -> None:
    case = _Case(tmp_path)
    case.rows += [
        case.claim("q-rd7-0605", hours=2),
        case.ending("q-rd7-0605", head="0" * 40, hours=1),
    ]
    assert case.plan() == [case.name()]


@pytest.mark.parametrize(
    "lane", ["q-rqc2-0605", "q-rdi3-0605", "q-iosread2-0605", "q-any-0605"]
)
@pytest.mark.parametrize("verdict", ["accepted", "refused", "incomplete"])
def test_a_readers_ready_ending_with_a_verdict_never_asks(
    tmp_path: Path, lane: str, verdict: str
) -> None:
    """A reader that accepts ends READY as a writer does; only its verdict cell tells them apart."""
    case = _Case(tmp_path)
    result = f"verdict={verdict} | rsd-check=READY"
    case.rows = [case.claim(lane), case.ending(lane, result)]
    assert case.plan() == []


@pytest.mark.parametrize("lane", ["q-rqc2-0605", "q-rd7-0605", "q-any-0605"])
@pytest.mark.parametrize(
    ("verdict", "asks"),
    [("accepted", False), ("Refused", False), ("incomplete", True), ("none", True)],
)
def test_only_a_verdict_word_answers_the_head(
    tmp_path: Path, lane: str, verdict: str, asks: bool
) -> None:
    case = _Case(tmp_path)
    cells = f"outcome=done | verdict={verdict} | rsd-check=NO-CHANGE"
    case.rows.append(_reading(case, lane, cells))
    lines = case.plan()
    assert lines == ([case.name()] if asks else [])


@pytest.mark.parametrize(
    ("mine", "other", "asks"),
    [("incomplete", "accepted", True), ("refused", "incomplete", False)],
)
def test_an_ending_of_two_changes_answers_each_by_its_own_part(
    tmp_path: Path, mine: str, other: str, asks: bool
) -> None:
    case = _Case(tmp_path)
    verdict = f"{PR.rpartition('#')[2]}:{mine},9990:{other}"
    prs, heads = f"{PR},omnimarket#9990", f"{case.head},{'0' * 40}"
    said = f"ticket=OMN-1 | outcome=done | verdict={verdict} | pr={prs} | head={heads}"
    case.rows.append(case.row("TERMINAL", "q-rqc2-0605", said, "read two", 1))
    lines = case.plan()
    assert lines == ([case.name()] if asks else [])


def _tick(
    case: _Case,
    *,
    running: int = 0,
    with_registry: bool = True,
    pool_full: bool = False,
    flags: tuple[str, ...] = (),
    limits_store: Any = None,
) -> list[str]:
    """Run the ten-minute fill job's own entry over the case; answer the lanes its runner was asked to place."""
    state, plans = case.root / "state", case.root / "plans"
    state.mkdir(exist_ok=True)
    plans.mkdir(exist_ok=True)
    settings = lane_queue.ModelLaneQueueSettings(
        max_running_lanes=40,
        runner="/runner.py",
        place_flags=("--flag",),
        secret_folder="/folder",
        secret_names=(),
    )
    case.queue().put_document(fill.SETTINGS_KEY, settings.model_dump_json())
    key = fill.load_queue_config(str(case.root))["lane_rows"]["command_env"]
    environ = {
        key: f"{sys.executable} {case.root / 'reader.py'} {case.root / 'rows.json'}",
        "ONEX_PR_WATCHER_STATE": str(
            case.root / ".claude_scratch" / "pr-watcher" / "state.json"
        ),
    }
    if with_registry:
        environ["OMNI_HOME"] = str(case.root)
    names = frozenset(f"r{number}" for number in range(running))
    ended = {
        row["row_lane"]: datetime.fromisoformat(row["raw_row"].partition(" | ")[0])
        for row in case.rows
        if row["row_type"] == "TERMINAL"
    }
    placed: list[str] = []

    def place(line: lane_queue.ModelLaneQueueLine) -> tuple[int, str]:
        placed.append(line.lane)
        return 0, f"PLACED lane={line.lane}"

    code = runtime_fill_tick.main(
        [
            "--state-dir",
            str(state),
            "--plans-today-dir",
            str(plans),
            # No pass is under this floor, so none raises the floor alarm.
            "--min-lanes",
            "1",
            "--max-lanes",
            "40",
            *flags,
        ],
        store=case.store,
        environ=environ,
        read_lanes=lambda _since, _until: fill.ModelLaneRows(
            claimed=names, running=names, terminal_at=ended
        ),
        settle_lanes=lambda lanes: ModelLaneSettlement(
            live=len(lanes.running), running=lanes.running
        ),
        make_placer=lambda _settings: place,
        read_advertisements=lambda: tuple(
            pool._ad(host.name, running=2 if pool_full else 0, at=datetime.now(UTC))
            for host in pool.TABLE.hosts
        ),
        place_judge=HandlerLabPoolPlace(
            table_source=lambda: pool.TABLE,
            environ={},
            down_hosts=lambda: (),
            bars_source=lambda _env: pool.BARS,
        ),
        now=lambda: datetime.now(UTC),
        limits_store=limits_store,
    )
    assert code == 0
    return placed


def test_the_ten_minute_fill_job_stores_and_places_the_reading_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = _Case(tmp_path)
    _written(case, monkeypatch)
    stores: list[Any] = []

    def stored(*_args: Any, **kwargs: Any) -> ModelSecondReaderLimits:
        stores.append(kwargs.get("store"))
        return ModelSecondReaderLimits(lookback_seconds=172800, max_lines_per_pass=4)

    monkeypatch.setattr(fill, "read_second_reader_limits", stored)
    # The given store holds no queue limits; the queue's own read answers without it.
    monkeypatch.setattr(
        fill,
        "read_queue_limits",
        lambda *_args, **_kwargs: ModelLaneQueueLimits(max_parallel=20),
    )
    given = InMemoryOverlayStore()
    asyncio.run(
        given.write_version(
            {
                "overlay_id": "fill_pod_limits",
                "loaded_at": datetime.now(UTC).isoformat(),
                "document": dict(FILL_POD_LIMITS),
            }
        )
    )
    placed = _tick(case, limits_store=given)
    assert _lines(case) == [case.name()]
    assert placed == [case.name()]
    assert stores == [given]


def test_a_full_pool_keeps_the_reading_stored_without_placing_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = _Case(tmp_path)
    _written(case, monkeypatch)
    assert _tick(case, pool_full=True) == []
    assert _lines(case) == [case.name()]
    row = case.queue().row(case.name())
    assert row is not None
    assert row["state"] == "released"
    assert row["attempts"] == 0
    assert "no pool host admits a test unit" in row["reason"]


@pytest.mark.parametrize(("running", "most"), [(38, 2), (39, 1), (40, 0), (45, 0)])
def test_the_fill_job_stores_no_more_lines_than_there_are_free_places(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, running: int, most: int
) -> None:
    case = _Case(tmp_path)
    _more_drafts(case, (8, 9))
    _written(case, monkeypatch)
    _tick(case, running=running)
    assert len(_lines(case)) == most
    # With no free place the ledger is not read for requests at all.
    assert (case.root / "rows.json.queries").exists() == bool(most)


def test_the_fill_job_takes_customer_changes_first_then_the_oldest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = _Case(tmp_path)
    case.rows = []
    for number, hours, title in (
        (7, 2, "feat(OMN-1): change"),
        (8, 30, "feat(OMN-1): change"),
        (9, 1, "fix(OMN-1): the Customer sign-in"),
    ):
        pr = f"omnimarket#{number}"
        facts = {**case.facts, "title": title}
        if pr == PR:
            case.facts = facts
        else:
            case.others[pr] = facts
        cells = f"ticket=OMN-1 | pr={pr}"
        claim = f"{cells} | delivers=AC1"
        case.rows.append(case.row("CLAIM", f"q-w{number}", claim, "", hours + 1))
        ending = f"{cells} | head={case.head} | rsd-check=READY"
        case.rows.append(case.row("TERMINAL", f"q-w{number}", ending, "", hours))
    _written(case, monkeypatch)
    order: list[str] = []
    for _ in range(3):
        # One free place each pass: the one line it stores is the next in order.
        before = set(_lines(case))
        _tick(case, running=39)
        added = set(_lines(case)) - before
        assert len(added) == 1
        order.append(added.pop().split("-")[2])
    assert order == ["9", "8", "7"]


def test_the_fill_job_goes_on_when_the_read_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    case = _Case(tmp_path)
    _written(case, monkeypatch)

    def refuse(*_args: Any, **_kwargs: Any) -> ModelSecondReaderLimits:
        raise RuntimeError("store down")

    monkeypatch.setattr(fill, "read_second_reader_limits", refuse)
    _tick(case)
    said = capsys.readouterr()
    assert "SECOND-READER-UNREAD pass failed: RuntimeError: store down" in said.err
    assert "FILL running=0" in said.out


@pytest.mark.parametrize("shape", ["dry_run", "no_registry"])
def test_the_fill_job_loads_nothing_on_a_dry_pass_or_without_the_clones(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    shape: str,
) -> None:
    case = _Case(tmp_path)
    _written(case, monkeypatch)
    _tick(
        case,
        with_registry=shape != "no_registry",
        flags=("--dry-run",) if shape == "dry_run" else (),
    )
    assert _lines(case) == []
    said = capsys.readouterr().err
    assert ("SECOND-READER-OFF" in said) == (shape == "no_registry")
