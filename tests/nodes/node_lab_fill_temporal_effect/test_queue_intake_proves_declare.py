# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Tests for the criteria a fill producer declares on a continuing-pull-request row."""

from __future__ import annotations

from collections.abc import Collection
from typing import Any

import pytest

from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.queue_intake import (
    HeadDelivers,
    ProvesDecision,
    batch_verdicts,
    build_producer_row,
    declare_or_park,
    declare_row_proves,
    delivers_line,
    delivers_of,
    park_key,
    row_verdict,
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


# A continued change whose line leaves a delivered label out (OMN-28196 AC4).
EIGHT = ("AC1", "AC2", "AC3", "AC4", "AC6", "AC7", "AC8", "AC9")
MANY = [f"AC{n}: criterion {n} -- falsifier: pytest tests/a.py" for n in range(1, 10)]
MARK = "DELIVERS-LEFT-OUT"


def _continued(
    proves: str,
    head: HeadDelivers,
    *said: str,
    pr: str = PR,
    criteria: list[str] = MANY,
    kind: str = "code",
    heads: dict[str, HeadDelivers] | None = None,
) -> tuple[tuple[str, ...], list[tuple[str, str]], list[str]]:
    """``(refusals, heads read, notes said)`` of one line at the door."""
    asked: list[tuple[str, str]] = []
    notes: list[str] = []

    def read(ref: str, ticket: str) -> HeadDelivers:
        asked.append((ref, ticket))
        return head if heads is None else heads[ref]

    quote = "\n".join([f"ticket-criteria: {TICKET}", *(f"> {c}" for c in criteria)])
    brief = "\n".join(
        [
            f"kind: {kind}",
            "fix-site: pkg@dev:src/pkg/app.py",
            quote,
            f"proves: {proves}",
            *said,
        ]
    )
    refusals = row_verdict(
        TICKET,
        "pkg",
        pr,
        brief,
        live_criteria=criteria,
        base_tree=_tree,
        public_repos=frozenset(),
        parked={},
        now=NOW,
        head_delivers=read,
        say=notes.append,
    )
    return refusals, asked, notes


def _cell(refusals: tuple[str, ...]) -> str:
    (only,) = [r for r in refusals if r.startswith(MARK)]
    return only.partition("`proves: ")[2].partition("`")[0]


@pytest.mark.parametrize(
    ("proves", "head", "cell"),
    [
        ("AC1", ("AC1", "AC2"), "AC1, AC2"),
        ("AC8, AC9", EIGHT, ", ".join(EIGHT)),
        ("AC8, AC9", EIGHT[:6], ", ".join(EIGHT)),
        ("AC1, AC3", ("AC1", "AC2"), "AC1, AC2, AC3"),
        ("AC10", ("AC2",), "AC2"),
        ("AC2", ("AC10", "AC2"), "AC2, AC10"),
    ],
)
def test_delivers_differs_refused_with_the_cell_to_use(
    proves: str, head: tuple[str, ...], cell: str
) -> None:
    refusals, asked, _ = _continued(proves, HeadDelivers(head))
    assert _cell(refusals) == cell
    assert asked == [(PR, TICKET)]
    again, _, _ = _continued(cell, HeadDelivers(head))
    assert again == ()


@pytest.mark.parametrize("proves", ["AC2, AC1", "AC1 AC2", "AC2, AC1, AC3"])
def test_delivers_differs_kept_when_nothing_is_left_out(proves: str) -> None:
    refusals, _, _ = _continued(proves, HeadDelivers(("AC1", "AC2")))
    assert not [r for r in refusals if r.startswith(MARK)]


def test_delivers_differs_label_off_the_ticket_is_refused_once() -> None:
    refusals, _, _ = _continued("AC1, AC12", HeadDelivers(("AC1",)))
    assert len(refusals) == 1
    assert refusals[0].startswith("CRITERIA-FIT")


def test_delivers_differs_printed_cell_passes_with_a_label_no_lane_shows() -> None:
    head = HeadDelivers(("AC1", "AC4"))
    refusals, _, _ = _continued("AC1", head, criteria=CRITERIA)
    assert _cell(refusals) == "AC1, AC4"
    assert len(refusals) == 1
    assert _continued("AC1, AC4", head, criteria=CRITERIA)[0] == ()


def test_delivers_differs_unread_contract_is_said_and_not_taken_as_empty() -> None:
    why = "head abc of pkg#7 cannot be read in the local clone"
    refusals, _, notes = _continued("AC1", HeadDelivers((), why))
    assert refusals == ()
    (note,) = notes
    assert why in note
    assert "not compared" in note
    assert _continued("AC1", HeadDelivers(("AC1",)))[2] == []


@pytest.mark.parametrize(
    ("said", "pr", "kind"),
    [
        ((), "-", "code"),
        ((f"cites-pr={PR}",), PR, "code"),
        ((f"supersedes-pr={PR}",), PR, "code"),
        ((), PR, "analysis"),
    ],
)
def test_delivers_differs_line_that_delivers_no_continued_change_is_not_read(
    said: tuple[str, ...], pr: str, kind: str
) -> None:
    refusals, asked, notes = _continued(
        "AC1", HeadDelivers(("AC1", "AC2")), *said, pr=pr, kind=kind
    )
    assert asked == []
    assert notes == []
    assert not [r for r in refusals if r.startswith(MARK)]


def test_delivers_differs_two_pull_requests_compare_the_pr_cell_only() -> None:
    heads = {PR: HeadDelivers(("AC1",)), "pkg#8": HeadDelivers(("AC1", "AC2"))}
    refusals, asked, _ = _continued("AC1", heads[PR], "cites-pr=pkg#8", heads=heads)
    assert refusals == ()
    assert asked == [(PR, TICKET)]


def test_delivers_differs_batch_hands_the_reader_to_each_line() -> None:
    quote = "\n".join([f"ticket-criteria: {TICKET}", *(f"> {c}" for c in MANY)])
    brief = f"kind: code\nfix-site: pkg@dev:src/pkg/app.py\n{quote}\nproves: AC1"
    ((_, refusals),) = batch_verdicts(
        [["q-a", TICKET, "pkg", "lab", PR, brief, "sonnet"]],
        live_criteria=MANY,
        base_tree=_tree,
        public_repos=frozenset(),
        parked={},
        now=NOW,
        head_delivers=lambda *_: HeadDelivers(("AC1", "AC2")),
    )
    assert _cell(refusals) == "AC1, AC2"


def test_delivers_differs_producer_row_that_drops_a_delivered_label_is_refused() -> (
    None
):
    """The producer names only what one lane shows; the pre-pull-request check wants the whole list."""
    row = build_producer_row(
        TICKET,
        "pkg",
        PR,
        f"kind: code\ncontinues-pr={PR}",
        ticket_title="Ticket title",
        ticket_text="src/pkg/app.py",
        ticket_state="Backlog",
        live_criteria=CRITERIA,
        pr_files=["src/pkg/app.py"],
        pr_title="Change the thing",
        contract={"delivers": ["AC1", "AC4"]},
        tree_for=_tree,
        public_repos=frozenset(),
        parked={},
        now=NOW,
        head_delivers=lambda *_: HeadDelivers(("AC1", "AC4")),
    )
    assert (row.status, row.brief) == ("refused", "")
    assert _cell(row.refusals) == "AC1, AC4"
