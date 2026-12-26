# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Tests for the criteria a fill producer declares on a continuing-pull-request row."""

from __future__ import annotations

import functools
import re
from collections.abc import Collection
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_lab_fill_temporal_effect import (
    runtime_lane_queue_fill as fill,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers import queue_intake
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.owed_criteria_lines import (
    TicketFacts,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.queue_intake import (
    HeadDelivers,
    ProvesDecision,
    build_producer_row,
    declare_or_park,
    declare_row_proves,
    delivers_line,
    delivers_of,
    park_key,
    row_verdict,
)
from tests.nodes.node_lab_fill_temporal_effect.test_queue_intake_continuation_delivers import (
    _Door,
    _git,
    _line,
)

pytestmark = pytest.mark.unit

NOW = "2026-12-18T11:05:00Z"
HOUR_AGO = "2026-12-18T10:05:00Z"
TICKET = "OMN-1"
PR = "pkg#7"
CRITERIA = [
    "AC1: the wait polls the page state",
    "AC2: the round runs each step once",
    "AC3: the overlay names the file",
    "AC4: integrated: the next three fills print less",
]
QUOTE = "ticket-criteria: OMN-1\n" + "\n".join(f"> {c}" for c in CRITERIA)
NON_INTEGRATED = ("AC1", "AC2", "AC3")
TREE = frozenset({"src/pkg/app.py"})
# The recorded cases of the 2026-12-18 11:05Z fill, by what the pull request declared.
PLAYWRIGHT_WAIT = {"title": "Playwright wait change", "contract": None}
LAUNCHD_ROUND: dict[str, Any] = {
    "title": "launchd round change",
    "contract": {"title": "The round", "requirements": []},
}
OVERLAY: dict[str, Any] = {"title": "overlay change", "contract": None}
DELIVERS_NONE: dict[str, Any] = {
    "title": "A contract that delivers nothing",
    "delivers": [],
    "requirements": [
        {"statement": "A queue row names its criterion."},
        {"statement": "A parked row is written once."},
    ],
}


def _tree(repo: str, base: str) -> Collection[str]:
    return TREE


@pytest.fixture
def door(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> _Door:
    return _Door(tmp_path, capsys)


def _decide(
    *,
    state: str = "Backlog",
    criteria: list[str] | None = None,
    pr_title: str = "Change the thing",
    contract: dict[str, Any] | None = None,
) -> ProvesDecision:
    return declare_row_proves(
        PR,
        TICKET,
        "Ticket title",
        state,
        CRITERIA if criteria is None else criteria,
        pr_title,
        contract,
    )


def _door(decision: ProvesDecision) -> tuple[str, ...]:
    brief = f"fix-site: pkg@dev:src/pkg/app.py\n{QUOTE}\n{decision.line}\nfix it"
    return row_verdict(
        TICKET,
        "pkg",
        PR,
        brief,
        live_criteria=CRITERIA,
        base_tree=_tree,
        public_repos=frozenset(),
        parked={},
        now=NOW,
    )


def test_fill_line_proves_scope_refused_when_nothing_declares_it() -> None:
    """The three recorded changes declared no criterion: the queue names none and never leaves the choice to the author."""
    for case in (PLAYWRIGHT_WAIT, OVERLAY, LAUNCHD_ROUND):
        got = _decide(contract=case["contract"])
        assert (got.kind, got.line, got.proves) == ("refuse", "", ())
        assert got.reason.startswith("SCOPE-UNDECLARED pkg#7 ")
        assert "`proves: AC1, AC2, AC3`" in got.reason
        assert "AC4" not in got.reason
        assert "narrow" not in got.reason
        assert "First step" not in got.reason
        assert declare_or_park(TICKET, PR, "brief", got, parked={}, now=NOW) == (
            None,
            None,
        )


def test_fill_line_proves_scope_refused_cell_is_one_the_runner_reads() -> None:
    got = _decide()
    cell = got.reason.partition("`proves:")[2].partition("`")[0]
    line = f"proves:{cell}"
    assert delivers_of(line) == NON_INTEGRATED
    assert delivers_line(line) == ""


def test_fill_line_proves_declared_delivered_labels_the_ticket_lists() -> None:
    contract = {"delivers": ["AC2", "AC9", "AC1"]}
    got = _decide(contract=contract)
    assert got.kind == "proves"
    assert got.proves == ("AC1", "AC2")
    assert "proves: AC1 AC2" in got.line


def test_fill_line_proves_declared_label_the_title_names_when_none_delivered() -> None:
    got = _decide(pr_title="AC3: name the file", contract={"delivers": ["AC9"]})
    assert got.kind == "proves"
    assert got.proves == ("AC3",)


def test_fill_line_proves_scope_refused_integrated_only_ticket_names_the_append() -> (
    None
):
    got = _decide(criteria=[CRITERIA[3]])
    assert (got.kind, got.line, got.proves) == ("refuse", "", ())
    assert "append-criteria OMN-1 --label AC5" in got.reason
    assert "`proves: AC5`" in got.reason


def test_fill_line_proves_parked_each_case_has_its_own_typed_reason() -> None:
    cases = {
        "ticket-closed": _decide(state="Done"),
        "ticket-closed-dup": _decide(state="Duplicate"),
        "no-labelled-criteria": _decide(criteria=["a criterion with no label"]),
        "contract-delivers-none": _decide(contract=DELIVERS_NONE),
    }
    reasons = {name: got.reason for name, got in cases.items()}
    assert reasons == {
        "ticket-closed": "ticket-closed",
        "ticket-closed-dup": "ticket-closed",
        "no-labelled-criteria": "no-labelled-criteria",
        "contract-delivers-none": "contract-delivers-none",
    }
    assert all(got.kind == "park" and got.line == "" for got in cases.values())


def test_fill_line_proves_parked_first_fill_writes_three_second_writes_none() -> None:
    decisions = [
        _decide(state="Done"),
        _decide(criteria=["no label here"]),
        _decide(contract=DELIVERS_NONE),
    ]
    first = [
        declare_or_park(TICKET, f"pkg#{n}", "brief", d, parked={}, now=NOW)
        for n, d in enumerate(decisions)
    ]
    assert [line for line, _ in first] == [None, None, None]
    keys = {park_key(TICKET, f"pkg#{n}", "brief") for n in range(3)}
    assert {key for _, key in first} == keys
    second = [
        declare_or_park(
            TICKET,
            f"pkg#{n}",
            "brief",
            d,
            parked=dict.fromkeys(keys, HOUR_AGO),
            now=NOW,
        )
        for n, d in enumerate(decisions)
    ]
    assert second == [(None, None)] * 3


def test_fill_line_proves_parked_row_carries_contract_title_and_requirements() -> None:
    got = _decide(contract=DELIVERS_NONE)
    assert PR in got.draft
    assert TICKET in got.draft
    assert "A contract that delivers nothing" in got.draft
    assert "A queue row names its criterion." in got.draft
    assert "A parked row is written once." in got.draft


def test_fill_line_proves_door_let_through_rows_have_no_criteria_fit_refusal() -> None:
    decisions = [
        _decide(contract={"delivers": ["AC2"]}),
        _decide(pr_title="AC1: poll", contract={"delivers": ["AC9"]}),
    ]
    assert {d.kind for d in decisions} == {"proves"}
    for decision in decisions:
        assert not [r for r in _door(decision) if r.startswith("CRITERIA-FIT")]


def test_fill_line_proves_door_parked_row_is_never_a_line() -> None:
    for decision in (_decide(state="Done"), _decide(contract=DELIVERS_NONE)):
        line, _key = declare_or_park(TICKET, PR, "brief", decision, parked={}, now=NOW)
        assert line is None


# Criteria one lane cannot show: the door refuses a `kind: code` line that proves one.
WHOLE_TREE = (
    "AC5: the fill declares it -- falsifier: uv run pytest tests -q -k fill_line in pkg"
)


@pytest.mark.parametrize(
    ("criteria", "pr_title", "contract", "kind", "proves"),
    [
        ([*CRITERIA, WHOLE_TREE], "Change", None, "refuse", ()),
        (CRITERIA, "Change", {"delivers": ["AC4", "AC2"]}, "proves", ("AC2",)),
        (CRITERIA, "AC4: print less", None, "refuse", ()),
        ([CRITERIA[3], WHOLE_TREE], "Change", None, "refuse", ()),
    ],
)
def test_fill_line_proves_door_code_row_never_binds_an_unshowable_criterion(
    criteria: list[str],
    pr_title: str,
    contract: dict[str, Any] | None,
    kind: str,
    proves: tuple[str, ...],
) -> None:
    got = _decide(criteria=criteria, pr_title=pr_title, contract=contract)
    assert (got.kind, got.proves) == (kind, proves)
    if kind == "refuse":
        assert got.line == ""
        assert "AC4" not in got.reason.partition("`proves:")[2]
        return
    quote = "\n".join(["ticket-criteria: OMN-1", *(f"> {c}" for c in criteria)])
    refusals = row_verdict(
        TICKET,
        "pkg",
        PR,
        f"kind: code\nfix-site: pkg@dev:src/pkg/app.py\n{quote}\n{got.line}\nfix it",
        live_criteria=criteria,
        base_tree=_tree,
        public_repos=frozenset(),
        parked={},
        now=NOW,
    )
    assert not [r for r in refusals if r.startswith("CRITERIA-FIT")]


# A continued change is stored with its head's open labels and every open label the author added (OMN-28196 AC4).
SCOPE = [
    "- [x] AC1: the wait polls -- falsifier: pytest tests/a.py",
    "- [ ] AC2: the round runs once -- falsifier: pytest tests/a.py",
    "- [ ] AC3: the overlay names the file -- falsifier: pytest tests/a.py",
    "- [ ] AC4: integrated: the lab shows it -- falsifier: read the receipt",
]
APPENDED = "- [ ] AC5: the new one -- falsifier: pytest tests/a.py"
#: The pull request the queue-load harness writes its watcher snapshot for.
WATCHED_PR = "omnimarket#7"
#: The line the hand-over reads for the CLAIM's ``delivers=`` cell.
CLAIM_LINE = re.compile(
    r"(?im)^[ \t]*[-*]?[ \t]*proves:[ \t]*(AC[0-9]+(?:[ \t]*,[ \t]*AC[0-9]+)*)[ \t]*$"
)


def _claim(brief: str) -> list[str]:
    """The labels the CLAIM of the job started from ``brief`` would carry."""
    launched = f"{brief}\n{delivers_line(brief)}"
    found = [x.strip() for m in CLAIM_LINE.finditer(launched) for x in m[1].split(",")]
    return list(dict.fromkeys(found))


@dataclass(frozen=True)
class Case:
    head: HeadDelivers
    typed: str
    want: list[str]
    said: tuple[str, ...] = ()
    appends: str = ""
    read_back: bool = False


CASES = {
    "added-open-label-kept": Case(HeadDelivers(("AC2",)), "AC2, AC3", ["AC2", "AC3"]),
    "label-off-the-ticket": Case(
        HeadDelivers(("AC2",)),
        "AC2, AC9",
        ["AC2"],
        ("AC9 is not a criterion of the ticket",),
    ),
    "other-order-unchanged": Case(
        HeadDelivers(("AC2", "AC3")), "AC3, AC2", ["AC3", "AC2"]
    ),
    "head-label-added": Case(
        HeadDelivers(("AC3",)), "AC2", ["AC2", "AC3"], ("added AC3",)
    ),
    "unread-contract": Case(
        HeadDelivers((), "head abc of pkg#7 cannot be read"),
        "AC2",
        ["AC2"],
        ("scope-unresolved:", "cannot be read"),
    ),
    "contract-without-a-list": Case(
        HeadDelivers((), "contracts/OMN-1.yaml has no delivers list to read"),
        "AC2",
        ["AC2"],
        ("scope-unresolved:",),
    ),
    "empty-list-is-read": Case(HeadDelivers(()), "AC2", ["AC2"]),
    "closed-criterion": Case(
        HeadDelivers(("AC1", "AC2")),
        "AC2",
        ["AC2"],
        ("AC1 is closed on the ticket",),
    ),
    "integrated-criterion": Case(HeadDelivers(("AC2", "AC4")), "AC2", ["AC2", "AC4"]),
    "append-not-read-back": Case(
        HeadDelivers(("AC2",)),
        "",
        ["AC2"],
        ("missing AC5 (not read back from OMN-1)",),
        appends="AC5",
    ),
    "append-read-back": Case(
        HeadDelivers(("AC2",)), "", ["AC2", "AC5"], appends="AC5", read_back=True
    ),
}


def _body(case: Case) -> str:
    said = [f"continues-pr={PR}"]
    if case.typed:
        said.append(f"proves: {case.typed}")
    if case.appends:
        said.append(f"appends-criterion: {case.appends}")
        said.append(
            f"first step: onex ticket append-criteria OMN-1 --label {case.appends}"
        )
    return "\n".join(said)


def _producer(case: Case) -> str:
    live = [*SCOPE, APPENDED] if case.read_back else SCOPE
    row = build_producer_row(
        TICKET,
        "pkg",
        PR,
        f"kind: code\n{_body(case)}",
        ticket_title="Ticket title",
        ticket_text="src/pkg/app.py",
        ticket_state="Backlog",
        live_criteria=live,
        pr_files=["src/pkg/app.py"],
        pr_title="AC2: change the thing",
        contract=None,
        tree_for=_tree,
        public_repos=frozenset(),
        parked={},
        now=NOW,
        head_delivers=lambda *_: case.head,
    )
    assert row.status == "write", row.refusals
    return row.brief


@pytest.mark.parametrize("name", CASES)
def test_delivers_corrected_at_the_producer_door(name: str) -> None:
    case = CASES[name]
    brief = _producer(case)
    # The producer names the title's label itself, so AC2 is the author's there when the line types none.
    assert _claim(brief) == list(delivers_of(brief))
    assert sorted(_claim(brief)) == sorted({*case.want, "AC2"})
    for said in case.said:
        assert said in brief


@pytest.mark.parametrize("name", CASES)
def test_delivers_corrected_at_queue_load(
    name: str, door: _Door, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = CASES[name]
    live = [*SCOPE, APPENDED] if case.read_back else SCOPE
    monkeypatch.setattr(
        fill,
        "_ticket_reader",
        lambda *_: lambda _ticket: TicketFacts("Backlog", "\n".join(live)),
    )
    monkeypatch.setattr(fill, "head_delivers_reader", lambda *_: lambda *_: case.head)
    quote = ["ticket-criteria: OMN-1", *(f"> {c}" for c in SCOPE)]
    brief = "\n".join(
        ["kind: code", "Read at: 2026-12-14T19:00:00Z", *quote, _body(case)]
    ).replace("\n", "\\n")
    code, answer = door.load(f"q-a\tOMN-1\tomnimarket\tlab\t{PR}\t{brief}\tsonnet\n")
    assert code == 0, answer
    assert _claim(door.brief()) == case.want
    assert door.delivers() == case.want
    for said in case.said:
        assert said in door.brief()


def _scope_line(proves: str) -> str:
    quote = ["ticket-criteria: OMN-1", *(f"> {c}" for c in SCOPE)]
    brief = "\n".join(
        ["kind: code", "Read at: 2026-12-14T19:00:00Z", *quote, f"proves: {proves}"]
    ).replace("\n", "\\n")
    return f"q-a\tOMN-1\tomnimarket\tlab\t{WATCHED_PR}\t{brief}\tsonnet\n"


def test_delivers_corrected_change_is_printed_and_the_head_is_written(
    door: _Door,
) -> None:
    door.head("delivers: [AC4]\n")
    door.head("delivers: [AC2]\n")
    first = _git(door.clone, "rev-parse", "HEAD")
    code, answer = door.load(_scope_line("AC3"))
    assert code == 0, answer
    assert f"head-revision: {first}" in door.brief()
    assert answer["delivers_corrected"]["q-a"].startswith("AC3 -> AC2, AC3")
    # Another head: the list is worked out again from the line as written.
    door.head("delivers: [AC3]\n")
    second = _git(door.clone, "rev-parse", "HEAD")
    code, answer = door.load(_scope_line("AC2"))
    assert code == 0, answer
    assert second != first
    assert f"head-revision: {second}" in door.brief()
    assert door.delivers() == ["AC2", "AC3"]


@pytest.mark.parametrize(
    ("contract", "want", "unresolved"),
    [
        ("delivers: []\n", ["AC2"], False),
        ("title: t\n", ["AC2"], True),
        ("delivers: [\n", ["AC2"], True),
    ],
)
def test_delivers_corrected_real_contract_reads(
    door: _Door, contract: str, want: list[str], unresolved: bool
) -> None:
    door.head(contract)
    code, answer = door.load(_line(proves="AC2"))
    assert code == 0, answer
    assert door.delivers() == want
    assert ("scope-unresolved:" in door.brief()) is unresolved


def test_delivers_corrected_list_with_no_open_criterion_is_still_refused(
    door: _Door,
) -> None:
    door.head("delivers: [AC1]\n")
    door.ticket("- [x] AC1: the door refuses -- falsifier: pytest tests/a.py")
    brief = _line(proves="AC1").replace("- [ ] AC2: the door", "- [x] AC1: the door")
    code, answer = door.load(brief)
    assert code == fill.EXIT_LINE_REFUSED, answer
    assert "carries no `proves:` line" in answer["refused"][0]["reason"]


def test_delivers_corrected_neither_door_refuses_a_difference() -> None:
    brief = _producer(Case(HeadDelivers(("AC2", "AC3")), "AC2", ["AC2", "AC3"]))
    assert _claim(brief) == ["AC2", "AC3"]
    assert "DELIVERS-LEFT-OUT" not in brief


@pytest.mark.parametrize(
    "criterion",
    [
        "integrated: the lab shows it -- falsifier: read the receipt",
        "the close path starts no process -- falsifier: a test with a stub fails at the merge base",
    ],
    ids=["integrated", "test-named-falsifier"],
)
def test_delivers_corrected_keeps_an_open_label_no_code_job_can_prove(
    door: _Door, criterion: str
) -> None:
    door.head("delivers: [AC4]\n")
    scope = f"- [ ] AC4: {criterion}"
    brief = "\n".join(
        [
            "kind: code",
            "Read at: 2026-12-14T19:00:00Z",
            "ticket-criteria: OMN-1",
            f"> {scope}",
            "proves: AC4",
        ]
    ).replace("\n", "\\n")
    code, answer = door.load(
        f"q-a\tOMN-1\tomnimarket\tlab\t{WATCHED_PR}\t{brief}\tsonnet\n"
    )
    assert code == 0, answer
    assert door.delivers() == ["AC4"]


# The state of a label is what the ticket says, never what the job line quotes (OMN-28196 AC4).
_OPEN_1 = "- [ ] AC1: the wait polls -- falsifier: pytest tests/a.py"
_TICKED_1 = "- [x] AC1: the wait polls -- falsifier: pytest tests/a.py"
_OPEN_2 = "- [ ] AC2: the round runs once -- falsifier: pytest tests/a.py"
_TICKED_2 = "- [x] AC2: the round runs once -- falsifier: pytest tests/a.py"


@dataclass(frozen=True)
class Stale:
    ticket: tuple[str, ...]
    quote: tuple[str, ...]
    head: tuple[str, ...]
    typed: str
    want: list[str]


STALE = {
    "head-label-the-line-does-not-quote": Stale(
        (_OPEN_1, _OPEN_2), (_OPEN_1,), ("AC1", "AC2"), "AC1", ["AC1", "AC2"]
    ),
    "typed-label-the-line-does-not-quote": Stale(
        (_OPEN_1, _OPEN_2), (_OPEN_1,), ("AC1",), "AC1, AC2", ["AC1", "AC2"]
    ),
    "quote-shows-a-ticked-label-as-open": Stale(
        (_TICKED_1, _OPEN_2), (_OPEN_1, _OPEN_2), ("AC1", "AC2"), "AC2", ["AC2"]
    ),
    "quote-shows-an-open-label-as-ticked": Stale(
        (_OPEN_1, _OPEN_2), (_OPEN_1, _TICKED_2), ("AC1",), "AC1, AC2", ["AC1", "AC2"]
    ),
}


def _load_stale(
    case: Stale,
    door: _Door,
    monkeypatch: pytest.MonkeyPatch,
    ticket: TicketFacts | None,
    head: HeadDelivers,
) -> tuple[dict[str, Any], list[str]]:
    """``queue-load`` of one stale line; the answer and every ticket the load read."""
    reads: list[str] = []

    def read(name: str) -> TicketFacts | None:
        reads.append(name)
        return ticket

    monkeypatch.setattr(fill, "_ticket_reader", lambda *_: functools.cache(read))
    monkeypatch.setattr(fill, "head_delivers_reader", lambda *_: lambda *_: head)
    brief = "\n".join(
        [
            "kind: code",
            "Read at: 2026-12-14T19:00:00Z",
            "ticket-criteria: OMN-1",
            *(f"> {c}" for c in case.quote),
            f"continues-pr={PR}",
            f"proves: {case.typed}",
        ]
    ).replace("\n", "\\n")
    code, answer = door.load(f"q-a\tOMN-1\tomnimarket\tlab\t{PR}\t{brief}\tsonnet\n")
    assert code == 0, answer
    return answer, reads


@pytest.mark.parametrize("name", STALE)
def test_delivers_corrected_state_is_the_tickets_not_the_quotes(
    name: str, door: _Door, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = STALE[name]
    _, reads = _load_stale(
        case,
        door,
        monkeypatch,
        TicketFacts("Backlog", "\n".join(case.ticket)),
        HeadDelivers(case.head),
    )
    assert door.delivers() == case.want
    assert _claim(door.brief()) == case.want
    assert reads == ["OMN-1"]


def test_delivers_corrected_an_evidence_line_does_not_reopen_a_ticked_label(
    door: _Door,
) -> None:
    door.head("delivers: [AC1, AC2]\n")
    door.ticket(_TICKED_1, _OPEN_2, "AC1: met, read on the lab")
    code, answer = door.load(_line(proves="AC2"))
    assert code == 0, answer
    assert door.delivers() == ["AC2"]


def test_delivers_corrected_reads_the_ticket_once_for_a_line(door: _Door) -> None:
    """The head's, the typed and the appended labels share one run of the ticket read command."""
    door.head("delivers: [AC2]\n")
    said = (
        "appends-criterion: AC3",
        "first step: onex ticket append-criteria OMN-1 --label AC3",
    )
    code, answer = door.load(_line(*said))
    assert code == 0, answer
    assert door.delivers() == ["AC2", "AC3"]
    assert door.ticket_reads() == ["OMN-1"]


def test_delivers_corrected_unread_ticket_keeps_typed_and_head_labels_at_queue_load(
    door: _Door,
) -> None:
    door.head("delivers: [AC3]\n")
    door.ticket()
    code, answer = door.load(_line(proves="AC2"))
    assert code == 0, answer
    assert door.delivers() == ["AC2", "AC3"]
    assert _claim(door.brief()) == ["AC2", "AC3"]
    assert "scope-unresolved: the ticket OMN-1 cannot be read" in door.brief()
    assert "is not a criterion" not in door.brief()
    assert answer["head_delivers_unread"] == [
        {"lane": "q-a", "reason": "the ticket OMN-1 cannot be read"}
    ]
    assert answer["delivers_corrected"] == {"q-a": "AC2 -> AC2, AC3; added AC3"}


def test_delivers_corrected_ticket_without_labelled_criteria_is_unresolved(
    door: _Door,
) -> None:
    door.head("delivers: [AC3]\n")
    door.ticket("no criteria are written here")
    code, answer = door.load(_line(proves="AC2"))
    assert code == 0, answer
    assert door.delivers() == ["AC2", "AC3"]
    assert "shows no labelled criteria" in door.brief()


def test_delivers_corrected_unread_head_is_named_in_the_queue_load_answer(
    door: _Door,
) -> None:
    door.watch("0" * 40)
    code, answer = door.load(_line(proves="AC2"))
    assert code == 0, answer
    assert door.delivers() == ["AC2"]
    (unread,) = answer["head_delivers_unread"]
    assert unread["lane"] == "q-a"
    assert "cannot be read" in unread["reason"]


def test_delivers_corrected_unread_head_is_printed_at_the_producer(
    capsys: pytest.CaptureFixture[str],
) -> None:
    _producer(CASES["unread-contract"])
    said = capsys.readouterr().err
    assert (
        "lane-queue DELIVERS pkg#7 on OMN-1: head abc of pkg#7 cannot be read" in said
    )


def test_delivers_corrected_unread_ticket_at_the_producer_door(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The producer is handed the criteria it read; with no labelled one it keeps typed and head labels."""
    scope = queue_intake.correct_delivers(
        TICKET,
        "kind: code\nproves: AC2",
        HeadDelivers(("AC3",)),
        lambda: None,
    )
    assert _claim(scope.brief) == ["AC2", "AC3"]
    assert scope.unread == "the ticket OMN-1 cannot be read"


def test_delivers_corrected_producer_takes_state_from_the_criteria_it_read() -> None:
    """A quote in the job text behind the producer's own cannot change a label's state."""
    stale = "\n".join(["ticket-criteria: OMN-1", f"> {_OPEN_1}", f"> {_TICKED_2}"])
    row = build_producer_row(
        TICKET,
        "pkg",
        PR,
        f"kind: code\n{stale}\ncontinues-pr={PR}\nproves: AC2",
        ticket_title="Ticket title",
        ticket_text="src/pkg/app.py",
        ticket_state="Backlog",
        live_criteria=[_TICKED_1, _OPEN_2],
        pr_files=["src/pkg/app.py"],
        pr_title="AC2: change the thing",
        contract=None,
        tree_for=_tree,
        public_repos=frozenset(),
        parked={},
        now=NOW,
        head_delivers=lambda *_: HeadDelivers(("AC1", "AC2")),
    )
    assert row.status == "write", row.refusals
    assert _claim(row.brief) == ["AC2"]


def test_delivers_corrected_unread_ticket_holds_back_an_appended_label(
    door: _Door,
) -> None:
    door.head("delivers: [AC3]\n")
    door.ticket()
    said = (
        "appends-criterion: AC5",
        "first step: onex ticket append-criteria OMN-1 --label AC5",
    )
    code, answer = door.load(_line(*said, proves="AC2, AC5"))
    assert code == 0, answer
    assert door.delivers() == ["AC2", "AC3"]
    assert "missing AC5 (not read back from OMN-1)" in door.brief()
