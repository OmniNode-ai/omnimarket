# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Tests for the criteria a fill producer declares on a continuing-pull-request row."""

from __future__ import annotations

import json
import re
from collections.abc import Collection
from pathlib import Path
from typing import Any, NamedTuple

import pytest

from omnimarket.nodes.node_lab_fill_temporal_effect import (
    runtime_lane_queue_fill as fill,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers import lane_queue
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.owed_criteria_lines import (
    TicketFacts,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.queue_intake import (
    HeadDelivers,
    ProducerRow,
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
)
from tests.nodes.node_lane_fill_tick_effect.test_open_change_delivers_corrected_omn28196 import (
    CLAIMED_EMPTY_EXEMPT,
    CLAIMED_WITH_EXEMPT,
    DESCRIPTION,
    UNSET,
    BackfillFixture,
)

WATCHED = "omnimarket#7"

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


# A continued line keeps the right list at both doors (OMN-28196 AC4). Every answer below is worked out by hand.
def _ac(number: int, *, closed: bool = False, text: str = "the door answers") -> str:
    box = "x" if closed else " "
    return f"- [{box}] AC{number}: {text} -- falsifier: pytest tests/a.py"


INTEGRATED = "integrated: the lab shows it"
QUOTED = [_ac(2), _ac(4)]


class Case(NamedTuple):
    """One case: the head's list (None when unread), the ticket (None when unread), the line, and the hand answer."""

    head: str | None
    ticket: list[str] | None
    said: tuple[str, ...]
    labels: tuple[str, ...] = ()
    exempt: str = ""
    printed: tuple[str, ...] = ()
    refused: str = ""


TYPED_AND_APPENDED = ("proves: AC2", "appends-criterion: AC6")
TWO_APPENDED = ("proves: AC2", "appends-criterion: AC6, AC7")
CASES = {
    "c01-pending-append": Case(
        "AC4",
        QUOTED,
        TYPED_AND_APPENDED,
        ("AC2", "AC4", "AC6"),
        "AC4",
        ("AC6 is pending",),
    ),
    "c02-typed-off-the-ticket": Case(
        "AC4",
        [_ac(4)],
        TYPED_AND_APPENDED,
        ("AC4", "AC6"),
        "AC4",
        ("AC2 is not a criterion of the ticket",),
    ),
    "c03-ticket-unread": Case(
        "AC4",
        None,
        TYPED_AND_APPENDED,
        ("AC2", "AC4", "AC6"),
        "AC4",
        ("scope-unresolved:",),
    ),
    "c04-head-unread": Case(
        None,
        QUOTED,
        TWO_APPENDED,
        ("AC2", "AC6", "AC7"),
        "none",
        ("scope-unresolved:", "AC6 is pending", "AC7 is pending"),
    ),
    "c04-head-and-ticket-unread": Case(
        None,
        None,
        TWO_APPENDED,
        ("AC2", "AC6", "AC7"),
        "none",
        ("scope-unresolved:",),
    ),
    "c05-doubled-with-head-unread": Case(
        None,
        [*QUOTED, _ac(6), _ac(6, text="another text")],
        TYPED_AND_APPENDED,
        refused="DOUBLED-LABEL OMN-1 AC6",
    ),
    "c06-open-then-closed": Case(
        "AC4",
        [*QUOTED, _ac(6), _ac(6, closed=True)],
        ("appends-criterion: AC6",),
        refused="DOUBLED-LABEL OMN-1 AC6",
    ),
    "c06-closed-then-open": Case(
        "AC4",
        [*QUOTED, _ac(6, closed=True), _ac(6)],
        ("appends-criterion: AC6",),
        refused="DOUBLED-LABEL OMN-1 AC6",
    ),
    "c07-appended-integrated": Case(
        "AC4",
        [_ac(2), _ac(4, closed=True), _ac(9, text=INTEGRATED)],
        ("appends-criterion: AC9",),
        refused="`proves:` names AC9, which one lane cannot show",
    ),
    "c08-head-all-closed": Case(
        "AC4",
        [_ac(2), _ac(4, closed=True)],
        ("proves: AC2",),
        ("AC2",),
        "none",
        ("AC4 is closed on the ticket",),
    ),
    "c09-appended-closed": Case(
        "AC4",
        [*QUOTED, _ac(6, closed=True)],
        ("appends-criterion: AC6",),
        ("AC4",),
        "AC4",
        ("AC6 is closed on the ticket",),
    ),
    "c12-head-integrated": Case(
        "AC9",
        [*QUOTED, _ac(9, text=INTEGRATED)],
        (),
        ("AC9",),
        "AC9",
    ),
}


def _exempt(brief: str) -> list[str]:
    return re.findall(r"(?m)^head-delivers: (.*)$", brief)


@pytest.fixture
def door(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> _Door:
    return _Door(tmp_path, capsys)


def _ticket_reads_as(
    monkeypatch: pytest.MonkeyPatch, ticket: list[str] | None
) -> list[str]:
    """What the ticket read answers at queue-load; returns the log of tickets asked for."""
    asked: list[str] = []

    def read(name: str) -> TicketFacts | None:
        asked.append(name)
        return None if ticket is None else TicketFacts("Backlog", "\n".join(ticket))

    monkeypatch.setattr(fill, "_ticket_reader", lambda *_: read)
    return asked


def _queue_line(said: tuple[str, ...]) -> str:
    brief = "\\n".join(
        [
            "kind: code",
            "Read at: 2026-12-14T19:00:00Z",
            f"ticket-criteria: {TICKET}",
            *(f"> {c}" for c in QUOTED),
            f"continues-pr={WATCHED}",
            *said,
        ]
    )
    return f"q-a\t{TICKET}\tomnimarket\tlab\t{WATCHED}\t{brief}\tsonnet\n"


def _set_head(door: _Door, head: str | None) -> None:
    if head is None:
        door.watch("0" * 40)
    else:
        door.head(f"delivers: [{head}]\n")


@pytest.mark.parametrize("name", CASES)
def test_delivers_corrected_at_queue_load(
    name: str, door: _Door, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = CASES[name]
    _ticket_reads_as(monkeypatch, case.ticket)
    _set_head(door, case.head)
    code, answer = door.load(_queue_line(case.said))
    if case.refused:
        assert code == fill.EXIT_LINE_REFUSED, answer
        assert case.refused in answer["refused"][0]["reason"]
        assert door.queue.document("q-a") is None
        return
    assert code == 0, answer
    assert door.delivers() == list(case.labels)
    assert delivers_of(door.brief()) == case.labels
    assert _exempt(door.brief()) == [case.exempt]
    for said in case.printed:
        assert said in door.brief()
    # The plan step parses the stored line again and finds the same list.
    stored = lane_queue.parse_line(door.queue.document("q-a") or "")
    assert delivers_of(lane_queue.task_text(stored)) == case.labels


def _producer_row(case: Case) -> ProducerRow:
    head = (
        HeadDelivers((), "head abc of pkg#7 cannot be read")
        if case.head is None
        else HeadDelivers((case.head,))
    )
    return build_producer_row(
        TICKET,
        "pkg",
        PR,
        "\n".join(["kind: code", f"continues-pr={PR}", *case.said]),
        ticket_title="Ticket title",
        ticket_text="src/pkg/app.py",
        ticket_state="Backlog",
        live_criteria=case.ticket,
        pr_files=["src/pkg/app.py"],
        pr_title="change the thing",
        contract=None,
        tree_for=_tree,
        public_repos=frozenset(),
        parked={},
        now=NOW,
        head_delivers=lambda *_: head,
    )


@pytest.mark.parametrize("name", CASES)
def test_delivers_corrected_at_the_producer_door(name: str) -> None:
    case = CASES[name]
    row = _producer_row(case)
    if case.ticket is None:
        # No row without the ticket's criteria, and no park: the next pass reads the ticket again.
        assert (row.status, row.brief, row.park_key) == ("refused", "", None)
        assert row.refusals[0].startswith("TICKET-UNREAD pkg#7 on OMN-1: ")
        return
    if case.refused:
        assert (row.status, row.brief) == ("refused", "")
        assert any(case.refused in said for said in row.refusals), row.refusals
        return
    assert row.status == "write", row.refusals
    assert delivers_of(row.brief) == case.labels
    assert _exempt(row.brief) == [case.exempt]
    for said in case.printed:
        assert said in row.brief


def _claimed_then_moved(
    door: _Door, said: tuple[str, ...], head: str | None
) -> tuple[tuple[str, ...], list[str]]:
    """Load, claim the job, move the head and load the same line again; the list and exempt part then stored."""
    _set_head(door, head)
    assert door.load(_queue_line(said))[0] == 0
    assert door.queue.lease("q-a", "run-1")
    assert door.queue.complete("q-a", "run-1")
    door.head("delivers: [AC2, AC4]\n")
    code, answer = door.load(_queue_line(said))
    assert code == 0, answer
    return delivers_of(door.brief()), _exempt(door.brief())


def test_delivers_corrected_c10_a_claimed_job_keeps_both_values(
    door: _Door, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ticket_reads_as(monkeypatch, QUOTED)
    got = _claimed_then_moved(door, ("appends-criterion: AC6",), "AC4")
    assert got == (("AC4", "AC6"), ["AC4"])
    assert door.delivers() == ["AC4", "AC6"]


def test_delivers_corrected_c11_a_claimed_empty_exempt_part_stays_empty(
    door: _Door, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ticket_reads_as(monkeypatch, QUOTED)
    got = _claimed_then_moved(door, ("proves: AC2",), None)
    assert got == (("AC2",), ["none"])
    assert door.delivers() == ["AC2"]


def test_delivers_corrected_reads_the_ticket_once(
    door: _Door, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[str] = []
    case = CASES["c01-pending-append"]
    door.head("delivers: [AC4]\n")
    read = fill.functools.cache(
        lambda name: (
            asked.append(name) or TicketFacts("Backlog", "\n".join(case.ticket or []))
        )
    )
    monkeypatch.setattr(fill, "_ticket_reader", lambda *_: read)
    assert door.load(_queue_line(case.said))[0] == 0
    assert asked == [TICKET]


def test_delivers_corrected_producer_ticket_read_without_criteria_parks() -> None:
    row = _producer_row(Case("AC4", [], ("proves: AC2",)))
    assert (row.status, row.reason) == ("park", "no-labelled-criteria")
    assert row.park_key


def test_delivers_corrected_backfill_lane_name_of_the_fixture(tmp_path: Path) -> None:
    fill = BackfillFixture(tmp_path, DESCRIPTION)
    names, skipped = fill.run()
    assert names == (fill.lane,), skipped


def test_delivers_corrected_backfill_claim_before_selection(tmp_path: Path) -> None:
    fill = BackfillFixture(tmp_path, DESCRIPTION)
    fill.claim(CLAIMED_WITH_EXEMPT)
    names, skipped = fill.run()
    assert (names, skipped) == ((), {"queued": 1})
    assert fill.queue.document(fill.lane) == fill.line(CLAIMED_WITH_EXEMPT)


@pytest.mark.parametrize("claimed", [CLAIMED_WITH_EXEMPT, CLAIMED_EMPTY_EXEMPT])
def test_delivers_corrected_backfill_claim_between_selection_and_enqueue(
    tmp_path: Path, claimed: str
) -> None:
    fill = BackfillFixture(tmp_path, DESCRIPTION)
    fill.store.arrives = lambda: fill.claim(claimed)
    names, skipped = fill.run()
    assert fill.store.arrives is None, "the barrier never ran"
    assert fill.queue.document(fill.lane) == fill.line(claimed)
    assert (names, skipped) == ((), {"already-stored": 1})
    assert fill.queue.row(fill.lane)["state"] == "done"


def test_delivers_corrected_backfill_claim_after_the_enqueue(tmp_path: Path) -> None:
    fill = BackfillFixture(tmp_path, DESCRIPTION)
    assert fill.run()[0] == (fill.lane,)
    stored = fill.queue.document(fill.lane)
    assert fill.queue.lease(fill.lane, "run-1")
    assert fill.queue.complete(fill.lane, "run-1")
    assert fill.run() == ((), {"queued": 1})
    assert fill.queue.document(fill.lane) == stored


def test_delivers_corrected_backfill_ticket_unread_is_not_a_ticket_without_criteria(
    tmp_path: Path,
) -> None:
    fill = BackfillFixture(tmp_path, UNSET)
    assert fill.run() == ((), {"ticket-unread": 1})
    assert fill.queue.document(fill.lane) is None


def test_delivers_corrected_backfill_missing_ticket_is_counted_unread(
    tmp_path: Path,
) -> None:
    fill = BackfillFixture(tmp_path, DESCRIPTION)
    (snapshot,) = tmp_path.glob("linear-*.json")
    snapshot.write_text(json.dumps({"operator": "op-id", "issues": []}))
    assert fill.run() == ((), {"ticket-unread": 1})


def test_delivers_corrected_backfill_ticket_read_without_criteria(
    tmp_path: Path,
) -> None:
    fill = BackfillFixture(tmp_path, "no checkbox here")
    assert fill.run() == ((), {"no-line-park": 1})
    assert fill.queue.document(fill.lane) is None
