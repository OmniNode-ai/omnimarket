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

from omnimarket.nodes.node_floor_fill_orchestrator.handlers.handler_floor_fill_work_queue import (
    HandlerFloorFillWorkQueue,
)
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
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_second_reader import (
    ModelSecondReaderLimits,
)
from tests.nodes.node_lab_fill_temporal_effect.test_queue_intake_continuation_delivers import (
    _Door,
)
from tests.nodes.node_lab_fill_temporal_effect.test_second_reader_lines_omn27838 import (
    LANE_STEM,
    _Draft,
)
from tests.nodes.node_lane_fill_tick_effect.test_open_change_delivers_corrected_omn28196 import (
    CLAIMED_EMPTY_EXEMPT,
    CLAIMED_WITH_EXEMPT,
    DESCRIPTION,
    UNSET,
    BackfillFixture,
)
from tests.unit.nodes.node_lab_fill_temporal_effect.owed_reading_seam import (
    Pass,
    listing,
    owed,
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
    "c13-head-label-the-ticket-never-had": Case(
        "AC8",
        QUOTED,
        ("proves: AC2",),
        ("AC2",),
        "none",
        ("AC8 is not a criterion of the ticket",),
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


# queue-load and a claim that arrives while it runs. Every case drives the real load over one in-memory store and places
# the other actor with a barrier on a named store write, never with a waiting time.
TEXT_KEY = "workqueue:document:q-a"
LIST_KEY = "workqueue:document:@delivers/q-a"
ROW_KEY = "workqueue:lease:q-a"


class _LoaderDied(BaseException):
    """The loading process stops here: nothing after this write reaches the store."""


def _plain_line(label: str, note: str = "") -> str:
    brief = "\\n".join(
        [
            "kind: code",
            "Read at: 2026-12-14T19:00:00Z",
            f"ticket-criteria: {TICKET}",
            *(f"> {c}" for c in CRITERIA),
            f"proves: {label}",
            *([note] if note else []),
        ]
    )
    return f"q-a\t{TICKET}\tomnimarket\tlab\tnone\t{brief}\tsonnet\n"


def _at_write(door: _Door, key: str, run: Any) -> list[Any]:
    """Run ``run`` once, just before the first write of new text at ``key``; the returned list holds its answer."""
    real = door.store.compare_and_set
    answers: list[Any] = []

    def write(name: str, expected: int, new: int, payload: str) -> bool:
        if name == key and not answers and _changes(door, name, payload):
            answers.append("running")
            answers[0] = run()
        return real(name, expected, new, payload)

    door.store.compare_and_set = write
    return answers


def _claim(door: _Door, *, finish: bool = True) -> bool:
    """A worker takes the job as the placer does: lease, mark started, then complete."""
    if not door.queue.lease("q-a", "run-1"):
        return False
    assert door.queue.mark_started("q-a", "run-1")
    if finish:
        assert door.queue.complete("q-a", "run-1")
    return True


def _lapse(door: _Door) -> None:
    """The reservation or lease on the row has run out: its end is written into the past."""
    read = door.store.load(ROW_KEY)
    row = json.loads(read.payload or "{}")
    row["expires_at"] = "2000-01-01T00:00:00+00:00"
    assert door.store.compare_and_set(
        ROW_KEY, read.version, read.version + 1, json.dumps(row)
    )


def _stored(door: _Door) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """The list the queue answers for the job and the list its stored text names."""
    return (
        fill._stored_delivers(door.queue, "q-a") or (),
        delivers_of(door.brief()),
    )


def _during_load(monkeypatch: pytest.MonkeyPatch, run: Any) -> None:
    """Run ``run`` once while the load reads the ticket, before the load looks at the row."""
    done: list[bool] = []

    def read(name: str) -> TicketFacts:
        if not done:
            done.append(True)
            run()
        return TicketFacts("Backlog", "\n".join(CRITERIA))

    monkeypatch.setattr(fill, "_ticket_reader", lambda *_: read)


@pytest.fixture
def loaded(door: _Door, monkeypatch: pytest.MonkeyPatch) -> _Door:
    """A job stored with AC1 and not yet taken."""
    _ticket_reads_as(monkeypatch, CRITERIA)
    door.watch("0" * 40)
    code, answer = door.load(_plain_line("AC1"))
    assert code == 0, answer
    return door


def test_delivers_corrected_load_claim_before_the_check(
    loaded: _Door, monkeypatch: pytest.MonkeyPatch
) -> None:
    _during_load(monkeypatch, lambda: _claim(loaded))
    code, answer = loaded.load(_plain_line("AC2"))
    assert code == fill.EXIT_LINE_REFUSED, answer
    assert answer["refused"][0]["reason"].startswith("needs-split: q-a claimed")
    assert _stored(loaded) == (("AC1",), ("AC1",))
    assert loaded.queue.row("q-a")["state"] == "refused"
    assert loaded.queue.row("q-a").get("expires_at") is None


def test_delivers_corrected_load_claim_just_before_the_row_is_held(
    loaded: _Door,
) -> None:
    """The claim lands after the load's first look and before its reservation: the repeated check reads it."""
    took = _at_write(loaded, ROW_KEY, lambda: _claim(loaded))
    code, answer = loaded.load(_plain_line("AC2"))
    assert took == [True]
    assert code == fill.EXIT_LINE_REFUSED, answer
    assert answer["refused"][0]["reason"].startswith("needs-split: q-a claimed")
    assert _stored(loaded) == (("AC1",), ("AC1",))


def test_delivers_corrected_load_job_a_worker_holds(
    loaded: _Door, monkeypatch: pytest.MonkeyPatch
) -> None:
    _during_load(monkeypatch, lambda: _claim(loaded, finish=False))
    before = loaded.queue.document("q-a")
    code, answer = loaded.load(_plain_line("AC2"))
    assert code == fill.EXIT_LINE_REFUSED, answer
    assert answer["not_loaded"] == ["q-a"]
    assert "held by run-1" in answer["refused"][0]["reason"]
    assert loaded.queue.document("q-a") == before
    assert _stored(loaded) == (("AC1",), ("AC1",))
    assert loaded.queue.row("q-a")["holder"] == "run-1"
    assert loaded.queue.row("q-a")["started_at"]


@pytest.mark.parametrize("key", [LIST_KEY, TEXT_KEY])
def test_delivers_corrected_load_claim_between_check_and_write(
    loaded: _Door, key: str
) -> None:
    """A worker that tries while the load writes is refused the job; it takes the new list afterwards."""
    tried = _at_write(loaded, key, lambda: loaded.queue.lease("q-a", "run-1"))
    code, answer = loaded.load(_plain_line("AC2"))
    assert tried == [False]
    assert code == 0, answer
    assert _stored(loaded) == (("AC2",), ("AC2",))
    assert loaded.queue.row("q-a") is None
    assert _claim(loaded)


def test_delivers_corrected_load_claim_after_the_write(loaded: _Door) -> None:
    assert loaded.load(_plain_line("AC2"))[0] == 0
    assert _claim(loaded)
    started = loaded.queue.row("q-a")["started_at"]
    code, answer = loaded.load(_plain_line("AC3"))
    assert code == fill.EXIT_LINE_REFUSED, answer
    assert _stored(loaded) == (("AC2",), ("AC2",))
    assert loaded.queue.row("q-a")["started_at"] == started


def test_delivers_corrected_load_reservation_runs_out(loaded: _Door) -> None:
    before = loaded.queue.document("q-a")

    def take() -> bool:
        _lapse(loaded)
        return _claim(loaded, finish=False)

    took = _at_write(loaded, LIST_KEY, take)
    code, answer = loaded.load(_plain_line("AC2"))
    assert took == [True]
    assert code == fill.EXIT_LINE_REFUSED, answer
    assert answer["not_loaded"] == ["q-a"]
    assert loaded.queue.document("q-a") == before
    assert _stored(loaded) == (("AC1",), ("AC1",))
    assert loaded.queue.row("q-a")["holder"] == "run-1"


@pytest.mark.parametrize(
    ("dies_at", "nth", "label"), [(TEXT_KEY, 1, "AC1"), (LIST_KEY, 2, "AC2")]
)
def test_delivers_corrected_load_loader_dies_holding_the_job(
    loaded: _Door, dies_at: str, nth: int, label: str
) -> None:
    """The job stays reserved until the reservation runs out, and a worker then reads one list, never a mix."""
    real = loaded.store.compare_and_set
    seen: list[str] = []

    def write(name: str, expected: int, new: int, payload: str) -> bool:
        if _changes(loaded, name, payload):
            seen.append(name)
        if seen.count(dies_at) >= nth:
            raise _LoaderDied
        return real(name, expected, new, payload)

    loaded.store.compare_and_set = write
    with pytest.raises(_LoaderDied):
        loaded.load(_plain_line("AC2"))
    loaded.store.compare_and_set = real
    assert not loaded.queue.lease("q-a", "run-1")
    assert _stored(loaded) == ((label,), (label,))
    _lapse(loaded)
    assert _claim(loaded)


def test_delivers_corrected_load_two_loads_at_once(loaded: _Door) -> None:
    second = _at_write(loaded, TEXT_KEY, lambda: loaded.load(_plain_line("AC3")))
    assert loaded.load(_plain_line("AC2"))[0] == 0
    ((second_code, second_answer),) = second
    assert second_code == fill.EXIT_LINE_REFUSED, second_answer
    assert "held by queue-load-" in second_answer["refused"][0]["reason"]
    assert second_answer["not_loaded"] == ["q-a"]
    assert _stored(loaded) == (("AC2",), ("AC2",))


def test_delivers_corrected_load_no_claim_at_all(loaded: _Door) -> None:
    code, answer = loaded.load(_plain_line("AC2"))
    assert code == 0, answer
    assert answer["stored_names"] == ["q-a"]
    assert "not_loaded" not in answer
    assert _stored(loaded) == (("AC2",), ("AC2",))
    assert loaded.queue.row("q-a") is None
    assert loaded.queue.pending() == ("q-a",)


def test_delivers_corrected_load_claim_during_the_load_keeps_the_text(
    loaded: _Door, monkeypatch: pytest.MonkeyPatch
) -> None:
    _during_load(monkeypatch, lambda: _claim(loaded))
    before = loaded.queue.document("q-a")
    code, answer = loaded.load(_plain_line("AC1", "one more line of the brief"))
    assert code == fill.EXIT_LINE_REFUSED, answer
    assert answer["not_loaded"] == ["q-a"]
    assert loaded.queue.document("q-a") == before
    assert loaded.queue.row("q-a")["state"] == "done"
    assert loaded.queue.row("q-a").get("expires_at") is None


def test_delivers_corrected_load_job_claimed_again_during_the_load(
    loaded: _Door, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A job sent before the load began, then reopened and sent again while it runs, was claimed meanwhile."""

    def again() -> None:
        assert loaded.queue.reopen("q-a", "the send left nothing running")
        assert _claim(loaded)

    assert _claim(loaded)
    before = loaded.queue.document("q-a")
    _during_load(monkeypatch, again)
    code, answer = loaded.load(_plain_line("AC1", "one more line of the brief"))
    assert code == fill.EXIT_LINE_REFUSED, answer
    assert answer["not_loaded"] == ["q-a"]
    assert loaded.queue.document("q-a") == before


def test_delivers_corrected_load_refusal_of_a_lapsed_job_releases_it(
    loaded: _Door,
) -> None:
    assert _claim(loaded, finish=False)
    _lapse(loaded)
    code, answer = loaded.load(_plain_line("AC2"))
    assert code == fill.EXIT_LINE_REFUSED, answer
    assert loaded.queue.row("q-a")["state"] == "refused"
    assert _stored(loaded) == (("AC1",), ("AC1",))


def test_delivers_corrected_load_held_line_stays_held(
    door: _Door, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ticket_reads_as(monkeypatch, CRITERIA)
    door.watch("0" * 40)
    for reason in ("first reason", "second reason"):
        code, answer = door.load(
            _plain_line("AC1"),
            held=("--held", "--reason", reason, "--until", "2999-01-01T00:00:00Z"),
        )
        assert code == 0, answer
        assert door.queue.row("q-a")["reason"] == reason
        assert door.queue.row("q-a")["state"] == "held"
        assert door.queue.row("q-a").get("expires_at") is None


def _changes(door: _Door, name: str, payload: str) -> bool:
    """Whether a write would change the row's text; a rewrite of the same text does not."""
    return door.store.load(name).payload != payload


def _stalled_before(door: _Door, key: str, run: Any, *, late: bool) -> list[Any]:
    """Stall the load just before its first new text at ``key``: its reservation lapses and ``run`` goes on.

    With ``late`` the stalled write lands while ``run`` is about to write ``key`` itself, otherwise after ``run``
    ended. The returned list holds what ``run`` answered."""
    real = door.store.compare_and_set
    pending: list[tuple[str, int, int, str]] = []
    landed: list[bool] = []
    answers: list[Any] = []

    def write(name: str, expected: int, new: int, payload: str) -> bool:
        if name == key and _changes(door, name, payload):
            if not answers:
                answers.append(None)
                pending.append((name, expected, new, payload))
                _lapse(door)
                answers[0] = run()
                return landed[0] if landed else real(name, expected, new, payload)
            if late and not landed:
                landed.append(real(*pending[0]))
        return real(name, expected, new, payload)

    door.store.compare_and_set = write
    return answers


def _ledger_without_claims(monkeypatch: pytest.MonkeyPatch) -> None:
    """The ledger read of a load that finds a changed list on a row a lapsed load left: no lane has claimed."""
    empty = fill.ModelLaneRows(frozenset(), frozenset())
    monkeypatch.setattr(fill, "_recent_lanes", lambda *_: empty)


@pytest.mark.parametrize("late", [False, True], ids=["after", "during"])
@pytest.mark.parametrize("key", [LIST_KEY, TEXT_KEY])
def test_delivers_corrected_load_lapsed_reservation_and_a_second_load(
    loaded: _Door, monkeypatch: pytest.MonkeyPatch, key: str, late: bool
) -> None:
    """The second load holds the job, so its text and list stay, wherever the stalled write falls."""
    _ledger_without_claims(monkeypatch)
    second = _stalled_before(
        loaded, key, lambda: loaded.load(_plain_line("AC3")), late=late
    )
    code, answer = loaded.load(_plain_line("AC2"))
    ((second_code, second_answer),) = second
    assert second_code == 0, second_answer
    assert second_answer["stored_names"] == ["q-a"]
    assert code == fill.EXIT_LINE_REFUSED, answer
    assert answer["not_loaded"] == ["q-a"]
    assert _stored(loaded) == (("AC3",), ("AC3",))


@pytest.mark.parametrize("key", [LIST_KEY, TEXT_KEY])
def test_delivers_corrected_load_lapsed_reservation_and_a_worker(
    loaded: _Door, key: str
) -> None:
    """A worker takes the lapsed job before the stalled write: the text it took is not written over."""
    before = loaded.queue.document("q-a")
    took = _stalled_before(
        loaded, key, lambda: _claim(loaded, finish=False), late=False
    )
    code, answer = loaded.load(_plain_line("AC2"))
    assert took == [True]
    assert code == fill.EXIT_LINE_REFUSED, answer
    assert answer["not_loaded"] == ["q-a"]
    assert loaded.queue.document("q-a") == before
    assert _stored(loaded) == (("AC1",), ("AC1",))


LIVE = [_ac(2), _ac(4)]
#: AC5 as the line quotes it, when the ticket has since dropped it or ticked it.
OBSOLETE = {"dropped": LIVE, "ticked": [*LIVE, _ac(5, closed=True)]}


def _obsolete_quote(pr: str, *said: str) -> list[str]:
    return [
        "kind: code",
        "Read at: 2026-12-14T19:00:00Z",
        f"ticket-criteria: {TICKET}",
        f"> {_ac(2)}",
        f"> {_ac(5)}",
        f"continues-pr={pr}",
        *said,
    ]


def _offered(reason: str) -> str:
    """The labels a refusal tells the author to put after ``proves:``."""
    return reason.rpartition("`proves:")[2].partition("`")[0].strip()


@pytest.mark.parametrize("state", OBSOLETE)
@pytest.mark.parametrize(
    ("head", "said"),
    [(None, ("proves: AC5",)), ("AC5", ()), (None, ())],
    ids=["typed", "head", "quoted-only"],
)
def test_delivers_corrected_obsolete_quoted_label_at_queue_load(
    head: str | None,
    said: tuple[str, ...],
    state: str,
    door: _Door,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A quoted label the live ticket no longer holds open is never offered back to the author."""
    _ticket_reads_as(monkeypatch, OBSOLETE[state])
    _set_head(door, head)

    def queued(*cells: str) -> str:
        brief = "\\n".join(_obsolete_quote(WATCHED, *cells))
        return f"q-a\t{TICKET}\tomnimarket\tlab\t{WATCHED}\t{brief}\tsonnet\n"

    code, answer = door.load(queued(*said))
    assert code == fill.EXIT_LINE_REFUSED, answer
    reason = answer["refused"][0]["reason"]
    assert "AC5 is " in reason
    assert _offered(reason) == "AC2"
    # The offered line loads.
    code, answer = door.load(queued("proves: AC2"))
    assert code == 0, answer
    assert door.delivers() == ["AC2"]


@pytest.mark.parametrize("state", OBSOLETE)
def test_delivers_corrected_obsolete_quoted_label_at_the_producer_door(
    state: str,
) -> None:
    def row(*said: str) -> ProducerRow:
        return build_producer_row(
            TICKET,
            "pkg",
            PR,
            "\n".join(_obsolete_quote(PR, *said)),
            ticket_title="Ticket title",
            ticket_text="src/pkg/app.py",
            ticket_state="Backlog",
            live_criteria=OBSOLETE[state],
            pr_files=["src/pkg/app.py"],
            pr_title="change the thing",
            contract=None,
            tree_for=_tree,
            public_repos=frozenset(),
            parked={},
            now=NOW,
            head_delivers=lambda *_: HeadDelivers(("AC5",)),
        )

    refused = row("proves: AC5")
    assert (refused.status, refused.brief) == ("refused", "")
    assert _offered(refused.refusals[0]) == "AC2, AC4"
    written = row("proves: AC2, AC5")
    assert written.status == "write", written.refusals
    assert delivers_of(written.brief) == ("AC2",)


def _every_job_held(monkeypatch: pytest.MonkeyPatch) -> None:
    """Another holds each job a load asks for, so the load stores none."""
    monkeypatch.setattr(
        HandlerFloorFillWorkQueue, "reserve", lambda *_: (False, None, "another")
    )


def test_delivers_corrected_load_owed_reading_not_loaded_stays_owed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    one = Pass(tmp_path, listing(owed("OMN-1", "AC1")))
    with monkeypatch.context() as held:
        _every_job_held(held)
        assert len(one.read()["not_loaded"]) == 1
    assert one.read()["stored_names"]


def test_delivers_corrected_load_second_reader_line_not_loaded_is_loaded_later(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        fill,
        "read_second_reader_limits",
        lambda *_args, **_kwargs: ModelSecondReaderLimits(
            lookback_seconds=172800, max_lines_per_pass=4
        ),
    )
    draft = _Draft(tmp_path)
    with monkeypatch.context() as held:
        _every_job_held(held)
        assert draft.plan() == []
    assert draft.plan() == [f"{LANE_STEM}{draft.head[:8]}-v"]


@pytest.mark.parametrize(
    ("ticket", "head"),
    [(None, "AC4"), (QUOTED, None), (None, None)],
    ids=["ticket", "head", "both"],
)
def test_delivers_corrected_load_unread_stores_and_queues_every_declared_label(
    ticket: list[str] | None,
    head: str | None,
    door: _Door,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An unread head or ticket blocks nothing: the declarations are kept, never an empty list, and the job queued."""
    _ticket_reads_as(monkeypatch, ticket)
    _set_head(door, head)
    code, answer = door.load(_queue_line(TYPED_AND_APPENDED))
    assert code == 0, answer
    declared = ["AC2", "AC4", "AC6"] if head else ["AC2", "AC6"]
    assert door.delivers() == declared
    assert door.queue.pending() == ("q-a",)
