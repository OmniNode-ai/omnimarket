# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Stage B, the summary, and the wrong versions each refused by its own case (OMN-28584).

Every text here is invented.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from omnimarket.nodes.node_dod_verify.services import ac_falsifier_checks
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers import queue_intake
from omnimarket.nodes.node_rsd_early_check_compute.handlers import (
    handler_rsd_early_summary as summary,
)
from omnimarket.nodes.node_rsd_early_check_compute.models.model_rsd_early_check import (
    EnumEarlyQuestion as Q,
)
from omnimarket.nodes.node_rsd_early_check_compute.models.model_rsd_early_check import (
    EnumEarlyVerdict as V,
)
from omnimarket.nodes.node_rsd_early_check_compute.models.model_rsd_early_check import (
    ModelBaseControl,
    ModelStartPapers,
)
from omnimarket.nodes.node_rsd_early_check_compute.models.model_rsd_early_summary import (
    ModelEarlyRow,
    ModelEarlySummaryRequest,
)
from omnimarket.nodes.node_rsd_early_check_compute.runtime_rsd_early_check import main
from omnimarket.nodes.node_rsd_early_check_compute.services import early_rules as check
from omnimarket.nodes.node_rsd_handover_check_effect.handlers import (
    handler_rsd_handover_check as handover,
)
from omnimarket.nodes.node_rsd_handover_check_effect.services.bounded_commands import (
    NotReadyError,
)

pytestmark = pytest.mark.unit

TICKET = "## Acceptance criteria\n\n- [ ] AC1: the kettle whistles\n- [ ] AC2: the lamp dims\n"


def _rendered(*bound: str) -> str:
    """A contract declaring AC1 and AC2 that binds ``bound``."""
    items = "".join(
        f"  - id: dod-{label.lower()}\n    binds_ac: [{label}]\n    checks:\n"
        "      - check_type: command\n"
        "        check_value: uv run pytest tests/test_kettle.py -q\n"
        for label in bound
    )
    acceptance = "".join(
        f'      - id: {label}\n        statement: "{label}: it works"\n'
        for label in ("AC1", "AC2")
    )
    return (
        "ticket_id: OMN-1\nrequirements:\n  - id: req-1\n    statement: Kettle.\n"
        f"    acceptance:\n{acceptance}dod_evidence:\n{items}"
    )


def _papers(**over: Any) -> ModelStartPapers:
    values: dict[str, Any] = {
        "job_id": "job-1",
        "ticket_id": "OMN-1",
        "job_text": "proves: AC1\n",
        "ticket_text": TICKET,
        "ticket_revision": "rev-1",
        "base_commit": "base-1",
    }
    values.update(over)
    return ModelStartPapers(**values)


def _said(papers: ModelStartPapers, question: Q) -> dict[V, tuple[str, ...]]:
    result = check.check_early(papers)
    return {f.verdict: f.labels for f in result.findings if f.question is question}


def test_early_check_rendered_contract_names_an_unbound_criterion() -> None:
    papers = _papers(rendered_contract=_rendered("AC1"))
    assert _said(papers, Q.UNBOUND_CRITERIA) == {V.CONTRADICTION: ("AC2",)}
    assert _said(papers, Q.INVALID_MAPPING) == {V.NOT_JUDGED: ()}


def test_early_check_rendered_contract_names_every_unbound_criterion() -> None:
    declared = _rendered("AC1").replace(
        "dod_evidence:",
        '      - id: AC3\n        statement: "AC3: it works"\ndod_evidence:',
    )
    papers = _papers(rendered_contract=declared)
    assert _said(papers, Q.UNBOUND_CRITERIA) == {V.CONTRADICTION: ("AC2", "AC3")}


def test_early_check_rendered_contract_refused_command_is_not_judged() -> None:
    prose = _rendered("AC1", "AC2").replace(
        "uv run pytest tests/test_kettle.py -q", "'Recorded: the tests passed'"
    )
    papers = _papers(rendered_contract=prose)
    assert _said(papers, Q.UNBOUND_CRITERIA) == {V.NOT_JUDGED: ()}
    assert _said(papers, Q.INVALID_MAPPING) == {V.NOT_JUDGED: ()}


@pytest.mark.parametrize("value", ["!!timestamp not-a-date", "!!bool maybe"])
def test_early_check_rendered_contract_unreadable_value_is_not_judged(
    value: str,
) -> None:
    papers = _papers(rendered_contract=f"ticket_id: OMN-1\nwhen: {value}\n")
    assert _said(papers, Q.INVALID_MAPPING) == {V.NOT_JUDGED: ()}


def test_early_check_rendered_contract_whole_agrees() -> None:
    papers = _papers(rendered_contract=_rendered("AC1", "AC2"))
    assert _said(papers, Q.UNBOUND_CRITERIA) == {V.AGREES: ()}
    assert _said(papers, Q.INVALID_MAPPING) == {V.AGREES: ()}


def test_early_check_rendered_contract_invalid_mapping() -> None:
    papers = _papers(rendered_contract="ticket_id: OMN-1\ndod_evidence: [1]\n")
    assert _said(papers, Q.INVALID_MAPPING) == {V.CONTRADICTION: ()}


@pytest.mark.parametrize(
    ("over", "verdict"),
    [
        ({"rendered_contract": None}, V.NOT_APPLICABLE),
        ({"rendered_contract": _rendered("AC1"), "ticket_id": None}, V.NOT_JUDGED),
    ],
)
def test_early_check_rendered_contract_missing_fact(
    over: dict[str, Any], verdict: V
) -> None:
    assert _said(_papers(**over), Q.UNBOUND_CRITERIA) == {verdict: ()}


def test_early_check_rendered_contract_follows_the_existing_rule(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Changing the one rule moves the hand-over check's answer and this one."""
    text = _rendered("AC1", "AC2")
    (tmp_path / "c.yaml").write_text(text, encoding="utf-8")

    def _names_ac9(*_: object, **__: object) -> tuple[list[Any], SimpleNamespace]:
        return [], SimpleNamespace(unbound_criteria=("AC9",))

    def _no_base(*_: object) -> None:
        return None

    monkeypatch.setattr(ac_falsifier_checks, "derive_falsifier_items", _names_ac9)
    monkeypatch.setattr(handover, "git_show", _no_base)
    with pytest.raises(NotReadyError) as refused:
        handover.HandlerRsdHandoverCheck()._static_contract_checks(
            "OMN-1", SimpleNamespace(root=tmp_path), "c.yaml", "base-1"
        )
    assert refused.value.item == "c.yaml:unbound:AC9"
    papers = _papers(rendered_contract=text)
    assert _said(papers, Q.UNBOUND_CRITERIA) == {V.CONTRADICTION: ("AC9",)}


@pytest.mark.parametrize(
    "job",
    [
        "proves: AC1, AC2\n",
        "- proves: ac1 AC2\nappends-criterion: AC2, AC3 and more\n",
        "```\nappends-criterion: AC4\n```\n> proves: AC5\n",
        "This job appends a criterion.\n",
        "+ proves: AC1\n",
        "proves: AC1.\n",
        "appends-criterion: AC2 and AC3\n",
        "appends-criterion: AC2, AC3\n",
        "~~~\nappends-criterion: AC4\n~~~\nappends-criterion: AC5\n",
        "~~~\n```\nappends-criterion: AC4\n~~~\n",
        "```\nappends-criterion: AC4\n``` end\nappends-criterion: AC5\n",
    ],
    ids=[
        "plain",
        "bullet-and-tail",
        "backtick-block",
        "sentence",
        "plus-bullet",
        "full-stop",
        "and-list",
        "comma-list",
        "tilde-block",
        "other-mark-inside",
        "text-after-closing-mark",
    ],
)
def test_early_check_pending_append_lines_read_as_the_queue_door_reads_them(
    job: str,
) -> None:
    assert check.claimed_labels(job) == queue_intake.delivers_of(job)
    assert check.appended_labels(job) == queue_intake.appended_labels(job)


def _continued(job: str, contract: str, **over: Any) -> ModelStartPapers:
    return _papers(
        job_text=job,
        continued=True,
        pinned_head="head-1",
        continued_contract=contract,
        **over,
    )


def _control(**over: Any) -> ModelBaseControl:
    values: dict[str, Any] = {
        "label": "AC1",
        "command": "pytest t.py",
        "ran_command": "pytest t.py",
        "at_commit": "base-1",
        "tests_selected": 1,
        "exit_code": 0,
        "work_kind": "change",
    }
    values.update(over)
    return ModelBaseControl(**values)


def _marked(**over: Any) -> ModelStartPapers:
    return _papers(change_sensitive_labels=("AC1",), controls=(_control(**over),))


def _case_subset() -> None:
    papers = _continued("proves: AC1\n", "delivers: [AC1, AC2]\n")
    assert _said(papers, Q.CONTINUED_SET) == {V.CONTRADICTION: ("AC2",)}
    equal = _continued("proves: AC1\n", "delivers: [AC1]\n")
    assert _said(equal, Q.CONTINUED_SET) == {V.AGREES: ()}


def _case_superset() -> None:
    papers = _continued("proves: AC1, AC2\n", "delivers: [AC1]\n")
    assert _said(papers, Q.CONTINUED_SET) == {V.CONTRADICTION: ("AC2",)}


def _case_one_sentence() -> None:
    job = "proves: AC8, AC9\nappends-criterion: AC8\n"
    assert _said(_papers(job_text=job), Q.UNKNOWN_LABEL) == {
        V.PENDING: ("AC8",),
        V.CONTRADICTION: ("AC9",),
    }


def _case_already_true() -> None:
    assert _said(_marked(), Q.BASE_GREEN) == {V.WARNING: ("AC1",)}


def _case_missing_test() -> None:
    papers = _marked(tests_selected=0, exit_code=5)
    assert _said(papers, Q.BASE_GREEN) == {V.NOT_JUDGED: ("AC1",)}
    assert _said(_marked(exit_code=1), Q.BASE_GREEN) == {V.AGREES: ("AC1",)}


def _case_newer_contract() -> None:
    papers = _continued(
        "proves: AC1\n", "delivers: [AC1]\n", rendered_contract="delivers: [AC2]\n"
    )
    assert _said(papers, Q.CONTINUED_SET) == {V.AGREES: ()}


def _case_missing_revision() -> None:
    papers = _papers(job_text="proves: AC9\n", ticket_revision=None)
    assert _said(papers, Q.UNKNOWN_LABEL) == {V.NOT_SCORABLE: ()}


def _verdicts(classes: tuple[str, str]) -> list[dict[str, Any]]:
    rows = tuple(
        ModelEarlyRow.model_validate(
            {"class": job_class, "papers": _papers(job_id=job_id, job_text=job)}
        )
        for job_class, job_id, job in zip(
            classes, ("j1", "j2"), ("proves: AC9\n", "proves: AC1\n"), strict=True
        )
    )
    done = summary.HandlerRsdEarlySummary().handle(ModelEarlySummaryRequest(rows=rows))
    return [result.model_dump() for _, result in done.results]


def _case_class() -> None:
    assert _verdicts(("failed", "good")) == _verdicts(("good", "failed"))


def _subset_accepted(
    claimed: tuple[str, ...], delivered: tuple[str, ...], *_: object
) -> list[Any]:
    verdict = V.AGREES if set(claimed) <= set(delivered) else V.CONTRADICTION
    return [check._finding(Q.CONTINUED_SET, verdict)]


def _superset_widened(
    claimed: tuple[str, ...], delivered: tuple[str, ...], *_: object
) -> list[Any]:
    verdict = V.AGREES if set(delivered) <= set(claimed) else V.CONTRADICTION
    return [check._finding(Q.CONTINUED_SET, verdict)]


def _one_sentence(job_text: str | None) -> tuple[str, ...]:
    return check.claimed_labels(job_text) if "appends" in (job_text or "") else ()


def _refusing(control: ModelBaseControl, papers: ModelStartPapers) -> V:
    return V.CONTRADICTION if control.exit_code == 0 else V.AGREES


def _missing_is_failure(control: ModelBaseControl, papers: ModelStartPapers) -> V:
    return V.WARNING if control.exit_code == 0 else V.AGREES


def _newer(papers: ModelStartPapers) -> str | None:
    return papers.rendered_contract or papers.continued_contract


def _empty_ticket(papers: ModelStartPapers) -> frozenset[str] | None:
    return frozenset()


def _class_leaks(row: ModelEarlyRow) -> Any:
    result = check.check_early(row.papers)
    return (
        result.model_copy(update={"findings": ()})
        if row.job_class == "good"
        else result
    )


WRONG: list[tuple[str, object, str, Callable[..., Any], Callable[[], None]]] = [
    ("subset-accepted", check, "judge_sets", _subset_accepted, _case_subset),
    ("superset-widened", check, "judge_sets", _superset_widened, _case_superset),
    ("one-sentence", check, "appended_labels", _one_sentence, _case_one_sentence),
    ("already-true-refuses", check, "base_verdict", _refusing, _case_already_true),
    (
        "missing-test-fails",
        check,
        "base_verdict",
        _missing_is_failure,
        _case_missing_test,
    ),
    ("newer-contract", check, "stage_a_contract", _newer, _case_newer_contract),
    ("missing-revision", check, "ticket_labels", _empty_ticket, _case_missing_revision),
    ("class-leaks", summary, "judge_row", _class_leaks, _case_class),
]


@pytest.mark.parametrize(
    ("module", "name", "wrong", "case"),
    [entry[1:] for entry in WRONG],
    ids=[entry[0] for entry in WRONG],
)
def test_early_check_wrong_version_is_refused(
    monkeypatch: pytest.MonkeyPatch,
    module: object,
    name: str,
    wrong: Callable[..., Any],
    case: Callable[[], None],
) -> None:
    case()
    monkeypatch.setattr(module, name, wrong)
    assert getattr(module, name) is wrong
    with pytest.raises(AssertionError):
        case()


def test_early_check_summary_shows_each_denominator(
    capsys: pytest.CaptureFixture[str],
) -> None:
    jobs = ("proves: AC8, AC9\nappends-criterion: AC8\n", "proves: AC1\n")
    lines = [
        json.dumps(
            {
                "class": "failed",
                "papers": _papers(job_id=f"j{n}", job_text=job).model_dump(mode="json"),
            }
        )
        for n, job in enumerate(jobs)
    ]
    assert main(lines, summary.HandlerRsdEarlySummary()) == 0
    out = capsys.readouterr().out
    assert "sum [failed] unknown_label pending: 1 of 2" in out
    assert "sum [failed] unknown_label contradiction: 1 of 2" in out
    assert "sum [failed] unknown_label agrees: 1 of 2" in out
    assert main([*lines, "{"], summary.HandlerRsdEarlySummary()) == 2
    assert "rows given 3, read 2, unread 1" in capsys.readouterr().out


def test_early_check_summary_prints_every_row_beside_an_unreadable_paper(
    capsys: pytest.CaptureFixture[str],
) -> None:
    rows = (
        _continued("proves: AC1\n", "when: 2026-13-45\n", job_id="j1"),
        _continued("proves: AC1\n", "delivers: [AC1]\n", job_id="j2"),
    )
    lines = [
        json.dumps({"class": "failed", "papers": row.model_dump(mode="json")})
        for row in rows
    ]
    assert main(lines, summary.HandlerRsdEarlySummary()) == 0
    out = capsys.readouterr().out
    assert "job j1 [failed] continued_set: not_judged - unreadable" in out
    assert "job j2 [failed] continued_set: agrees" in out
