# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A writer that ends READY gets one reading line for its draft, with no words asking for it (OMN-27838).

Every case runs the real ``queue-plan`` verb over a stand-in ledger that honours the query's kinds, term and lanes.
The rows are the recorded case with its names replaced: a claim with ``delivers=`` and no work kind, and the ending
that carries ``pr=``, ``head=`` and ``rsd-check=READY``.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_lab_fill_temporal_effect import (
    runtime_lane_queue_fill as fill,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_second_reader import (
    ModelSecondReaderLimits,
)
from tests.nodes.node_lab_fill_temporal_effect import (
    test_second_reader_lines_omn27838 as harness,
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
    log.write(query.get("term", "") + "\n")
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
    # A review claim's READY ending brings the claim itself into the history read.
    cells = "ticket=OMN-1 | work-kind=review"
    case.rows = [case.claim(cells=cells, text=words), case.ending()]
    assert case.plan() == []


def test_the_history_read_names_the_lanes(tmp_path: Path) -> None:
    case = _Case(tmp_path)
    assert case.plan() == [case.name()]
    terms = (tmp_path / "rows.json.queries").read_text().splitlines()
    assert {"rsd-check=", "rsd-handover=", "lane="} <= set(terms)


@pytest.mark.parametrize("term", ["lane=", "rsd-check="])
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


def _dry(case: _Case, capsys: pytest.CaptureFixture[str]) -> str:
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
    return capsys.readouterr().out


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
    monkeypatch.setattr(
        fill, "load_text", lambda *a, **k: loads.append(a) or real_load(*a, **k)
    )
    before = json.dumps(case.queue().rows(), sort_keys=True, default=str)
    said = _dry(case, capsys)
    assert f"eligible 3, would load {would}" in said
    assert not loads
    assert json.dumps(case.queue().rows(), sort_keys=True, default=str) == before
    for number in (7, 8, 9):
        key = f"{fill.SECOND_READER_PREFIX}omnimarket#{number}@{case.head}"
        assert case.queue().document(key) is None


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
