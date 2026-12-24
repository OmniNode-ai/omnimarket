# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Tests for the criteria a fill producer declares on a continuing-pull-request row."""

from __future__ import annotations

from collections.abc import Collection
from typing import Any

import pytest

from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.queue_intake import (
    ProvesDecision,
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
