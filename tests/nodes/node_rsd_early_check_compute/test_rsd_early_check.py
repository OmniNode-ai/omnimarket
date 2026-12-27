# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The before-start check (OMN-28584). Every text here is invented."""

from __future__ import annotations

from typing import Any

import pytest

from omnimarket.nodes.node_rsd_early_check_compute.handlers.handler_rsd_early_check import (
    HandlerRsdEarlyCheck,
)
from omnimarket.nodes.node_rsd_early_check_compute.models.model_rsd_early_check import (
    EnumEarlyQuestion as Q,
)
from omnimarket.nodes.node_rsd_early_check_compute.models.model_rsd_early_check import (
    EnumEarlyVerdict as V,
)
from omnimarket.nodes.node_rsd_early_check_compute.models.model_rsd_early_check import (
    ModelEarlyCheckResult,
    ModelStartPapers,
)

pytestmark = pytest.mark.unit

TICKET = """## Acceptance criteria

- [ ] AC1: the kettle whistles
- [ ] AC2: the lamp dims
- [ ] AC3: the door chimes
"""
DOUBLED = TICKET + "- [ ] AC2: the lamp turns blue\n"
JOB = "Fix the kettle.\nproves: AC1\n"


def _contract(*labels: str) -> str:
    return f"ticket_id: OMN-1\ndelivers: [{', '.join(labels)}]\n"


def _papers(**over: Any) -> ModelStartPapers:
    values: dict[str, Any] = {
        "job_id": "job-1",
        "ticket_id": "OMN-1",
        "job_text": JOB,
        "ticket_text": TICKET,
        "ticket_revision": "rev-1",
        "base_commit": "base-1",
    }
    values.update(over)
    return ModelStartPapers(**values)


def _continued(job: str, *delivered: str, **over: Any) -> ModelStartPapers:
    return _papers(
        job_text=job,
        continued=True,
        pinned_head="head-1",
        continued_contract=_contract(*delivered),
        **over,
    )


def _check(papers: ModelStartPapers) -> ModelEarlyCheckResult:
    return HandlerRsdEarlyCheck().handle(papers)


def _said(papers: ModelStartPapers, question: Q) -> dict[V, tuple[str, ...]]:
    return {
        f.verdict: f.labels for f in _check(papers).findings if f.question is question
    }


def test_early_check_duplicate_label_is_a_contradiction() -> None:
    assert _said(_papers(ticket_text=DOUBLED), Q.DUPLICATE_LABEL) == {
        V.CONTRADICTION: ("AC2",)
    }
    assert _said(_papers(), Q.DUPLICATE_LABEL) == {V.AGREES: ()}


def test_early_check_unknown_label_is_a_contradiction() -> None:
    papers = _papers(job_text="proves: AC1, AC9\n")
    assert _said(papers, Q.UNKNOWN_LABEL) == {V.CONTRADICTION: ("AC9",)}
    assert _said(_papers(), Q.UNKNOWN_LABEL) == {V.AGREES: ()}
    assert _check(papers).claimed_labels == ("AC1", "AC9")


def test_early_check_pending_append_is_matched_label_by_label() -> None:
    job = "proves: AC1, AC8, AC9\nappends-criterion: AC8\n"
    assert _said(_papers(job_text=job), Q.UNKNOWN_LABEL) == {
        V.PENDING: ("AC8",),
        V.CONTRADICTION: ("AC9",),
    }


@pytest.mark.parametrize(
    "sentence",
    [
        "A criterion is appended by this job.",
        "> appends-criterion: AC9",
        "```\nappends-criterion: AC9\n```",
    ],
)
def test_early_check_pending_append_needs_its_own_instruction(sentence: str) -> None:
    papers = _papers(job_text=f"proves: AC9\n{sentence}\n")
    assert _said(papers, Q.UNKNOWN_LABEL) == {V.CONTRADICTION: ("AC9",)}


def test_early_check_continued_set_equal_agrees() -> None:
    papers = _continued("proves: AC1, AC2\n", "AC2", "AC1")
    assert _said(papers, Q.CONTINUED_SET) == {V.AGREES: ()}


@pytest.mark.parametrize(
    ("job", "labels"),
    [("proves: AC1\n", ("AC2",)), ("proves: AC1, AC3\n", ("AC2", "AC3"))],
)
def test_early_check_continued_set_fewer_or_other_needs_a_reason(
    job: str, labels: tuple[str, ...]
) -> None:
    papers = _continued(job, "AC1", "AC2")
    assert _said(papers, Q.CONTINUED_SET) == {V.CONTRADICTION: labels}
    with_reason = _continued(job, "AC1", "AC2", stated_reason="AC2 moved away")
    assert _said(with_reason, Q.CONTINUED_SET) == {V.AGREES: ()}


def test_early_check_continued_set_superset_only_appended_are_pending() -> None:
    job = "proves: AC1, AC2, AC3\nappends-criterion: AC2\n"
    papers = _continued(job, "AC1")
    assert _said(papers, Q.CONTINUED_SET) == {
        V.PENDING: ("AC2",),
        V.CONTRADICTION: ("AC3",),
    }


@pytest.mark.parametrize(
    "over",
    [
        {"pinned_head": None},
        {"continued_contract": None},
        {"continued_contract": "a: ["},
        {"continued_contract": "- just\n- a list\n"},
    ],
)
def test_early_check_continued_set_without_a_readable_contract_is_not_judged(
    over: dict[str, Any],
) -> None:
    values = {"pinned_head": "head-1", "continued_contract": _contract("AC1")}
    values.update(over)
    papers = _papers(continued=True, **values)
    assert set(_said(papers, Q.CONTINUED_SET)) == {V.NOT_JUDGED}


def test_early_check_continued_set_new_work_is_not_applicable() -> None:
    assert set(_said(_papers(), Q.CONTINUED_SET)) == {V.NOT_APPLICABLE}


def test_early_check_continued_set_reads_no_newer_contract() -> None:
    """Stage A reads the contract at the pinned head, never a rendered one."""
    papers = _continued("proves: AC1\n", "AC1", rendered_contract=_contract("AC2"))
    assert _said(papers, Q.CONTINUED_SET) == {V.AGREES: ()}


@pytest.mark.parametrize("missing", ["ticket_revision", "ticket_text"])
def test_early_check_not_scorable_without_a_ticket_revision(missing: str) -> None:
    papers = _papers(job_text="proves: AC9\n", **{missing: None})
    for question in (Q.DUPLICATE_LABEL, Q.UNKNOWN_LABEL, Q.CONTINUED_SET):
        assert _said(papers, question) == {V.NOT_SCORABLE: ()}


@pytest.mark.parametrize("job", [None, "Fix the kettle.\n"])
def test_early_check_not_scorable_without_a_claim_still_reads_duplicates(
    job: str | None,
) -> None:
    papers = _papers(job_text=job, ticket_text=DOUBLED)
    assert _said(papers, Q.DUPLICATE_LABEL) == {V.CONTRADICTION: ("AC2",)}
    assert _said(papers, Q.UNKNOWN_LABEL) == {V.NOT_SCORABLE: ()}
    assert _said(papers, Q.CONTINUED_SET) == {V.NOT_SCORABLE: ()}


def _control(**over: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "label": "AC1",
        "command": "pytest tests/test_kettle.py",
        "ran_command": "pytest tests/test_kettle.py",
        "at_commit": "base-1",
        "tests_selected": 2,
        "exit_code": 0,
        "work_kind": "change",
    }
    values.update(over)
    return values


def _base(marked: tuple[str, ...] | None = ("AC1",), **over: Any) -> ModelStartPapers:
    return _papers(change_sensitive_labels=marked, controls=(_control(**over),))


def test_early_check_base_green_is_a_warning() -> None:
    assert _said(_base(), Q.BASE_GREEN) == {V.WARNING: ("AC1",)}
    assert _said(_base(exit_code=1), Q.BASE_GREEN) == {V.AGREES: ("AC1",)}


@pytest.mark.parametrize(
    "over",
    [
        {"work_kind": "delivered"},
        {"work_kind": "maintenance"},
        {"work_kind": "test_only"},
    ],
)
def test_early_check_base_green_not_applicable_by_work_kind(
    over: dict[str, Any],
) -> None:
    assert _said(_base(**over), Q.BASE_GREEN) == {V.NOT_APPLICABLE: ("AC1",)}


def test_early_check_not_applicable_when_the_job_does_not_mark_it() -> None:
    assert _said(_base(marked=()), Q.BASE_GREEN) == {V.NOT_APPLICABLE: ("AC1",)}


@pytest.mark.parametrize(
    "over",
    [
        {"tests_selected": 0, "exit_code": 5},
        {"tests_selected": 0, "exit_code": 0},
        {"tests_selected": None},
        {"exit_code": None},
        {"exit_code": 4},
        {"ran_command": "pytest tests/test_other.py"},
        {"at_commit": "base-2"},
        {"work_kind": None},
    ],
)
def test_early_check_missing_test_or_fact_is_not_judged(
    over: dict[str, Any],
) -> None:
    assert _said(_base(**over), Q.BASE_GREEN) == {V.NOT_JUDGED: ("AC1",)}


def test_early_check_missing_test_marks_unread_is_not_judged() -> None:
    assert _said(_base(marked=None), Q.BASE_GREEN) == {V.NOT_JUDGED: ("AC1",)}
    assert set(_said(_papers(), Q.BASE_GREEN)) == {V.NOT_JUDGED}


@pytest.mark.parametrize(
    "fenced",
    ["~~~\nappends-criterion: AC9\n~~~", "~~~text\nappends-criterion: AC9\n~~~"],
)
def test_early_check_pending_append_ignores_a_tilde_block(fenced: str) -> None:
    papers = _papers(job_text=f"proves: AC9\n{fenced}\n")
    assert _said(papers, Q.UNKNOWN_LABEL) == {V.CONTRADICTION: ("AC9",)}


@pytest.mark.parametrize("revision", ["", "  \n "])
def test_early_check_not_scorable_with_a_blank_revision(revision: str) -> None:
    papers = _papers(job_text="proves: AC9\n", ticket_revision=revision)
    for question in (Q.DUPLICATE_LABEL, Q.UNKNOWN_LABEL, Q.CONTINUED_SET):
        assert _said(papers, question) == {V.NOT_SCORABLE: ()}


@pytest.mark.parametrize(
    "job",
    ["proves: AC1, AC2, AC3\n", "proves: AC1, AC3\n", "proves: AC1\n"],
)
def test_early_check_continued_set_stated_reason_covers_any_difference(
    job: str,
) -> None:
    """More, other or fewer labels: one rule, and a stated reason settles it."""
    papers = _continued(job, "AC1", "AC2", stated_reason="scope moved")
    assert _said(papers, Q.CONTINUED_SET) == {V.AGREES: ()}


@pytest.mark.parametrize("reason", ["", "   "])
def test_early_check_continued_set_blank_reason_is_no_reason(reason: str) -> None:
    papers = _continued("proves: AC1, AC3\n", "AC1", stated_reason=reason)
    assert _said(papers, Q.CONTINUED_SET) == {V.CONTRADICTION: ("AC3",)}


@pytest.mark.parametrize(
    "contract",
    [
        "when: 2026-13-45\n",
        "a: !!timestamp not-a-date\n",
        "a: !!bool maybe\n",
    ],
)
def test_early_check_continued_set_unreadable_value_is_not_judged(
    contract: str,
) -> None:
    papers = _papers(continued=True, pinned_head="head-1", continued_contract=contract)
    found = [f for f in _check(papers).findings if f.question is Q.CONTINUED_SET]
    assert [f.verdict for f in found] == [V.NOT_JUDGED]
    assert "unreadable" in found[0].reason


def test_early_check_continued_set_absent_delivers_means_every_criterion() -> None:
    values: dict[str, Any] = {
        "continued": True,
        "pinned_head": "head-1",
        "continued_contract": "ticket_id: OMN-1\n",
    }
    every = _papers(job_text="proves: AC1, AC2, AC3\n", **values)
    assert _said(every, Q.CONTINUED_SET) == {V.AGREES: ()}
    one = _papers(job_text="proves: AC1\n", **values)
    assert _said(one, Q.CONTINUED_SET) == {V.CONTRADICTION: ("AC2", "AC3")}


def test_early_check_pending_append_stays_pending_in_a_mixed_set() -> None:
    job = "proves: AC1, AC3\nappends-criterion: AC3\n"
    papers = _continued(job, "AC1", "AC2")
    assert _said(papers, Q.CONTINUED_SET) == {
        V.CONTRADICTION: ("AC2",),
        V.PENDING: ("AC3",),
    }


def test_early_check_pending_append_reads_every_appended_label() -> None:
    job = "proves: AC8, AC9\nappends-criterion: AC8, AC9\n"
    papers = _papers(job_text=job)
    assert _said(papers, Q.UNKNOWN_LABEL) == {V.PENDING: ("AC8", "AC9")}


def test_early_check_duplicate_label_names_the_same_words_twice() -> None:
    twice = TICKET + "- [x] AC2: the lamp dims\n"
    assert _said(_papers(ticket_text=twice), Q.DUPLICATE_LABEL) == {
        V.CONTRADICTION: ("AC2",)
    }
    unheaded = "- AC1: the kettle whistles\n- AC1: the kettle whistles\n"
    assert _said(_papers(ticket_text=unheaded), Q.DUPLICATE_LABEL) == {
        V.CONTRADICTION: ("AC1",)
    }


def test_early_check_duplicate_label_names_every_doubled_label() -> None:
    twice = TICKET + "- [ ] AC1: the kettle hums\n- [ ] AC3: the door chimes\n"
    assert _said(_papers(ticket_text=twice), Q.DUPLICATE_LABEL) == {
        V.CONTRADICTION: ("AC1", "AC3")
    }


def test_early_check_base_green_without_a_base_commit_is_missing_test_fact() -> None:
    papers = _papers(
        base_commit=None,
        change_sensitive_labels=("AC1",),
        controls=(_control(at_commit=None),),
    )
    assert _said(papers, Q.BASE_GREEN) == {V.NOT_JUDGED: ("AC1",)}


@pytest.mark.parametrize(
    "ran",
    ["pytest tests/test_kettle.py -x", "pytest tests/test_kettle", "pytest"],
)
def test_early_check_base_green_needs_the_whole_identical_command(ran: str) -> None:
    assert _said(_base(ran_command=ran), Q.BASE_GREEN) == {V.NOT_JUDGED: ("AC1",)}


def test_early_check_base_green_judges_every_control() -> None:
    papers = _papers(
        change_sensitive_labels=("AC1", "AC2"),
        controls=(_control(exit_code=1), _control(label="AC2")),
    )
    assert _said(papers, Q.BASE_GREEN) == {
        V.AGREES: ("AC1",),
        V.WARNING: ("AC2",),
    }
