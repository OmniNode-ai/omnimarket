# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The observed columns and counts of early rows, with wrong versions (OMN-28584). All invented."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from typing import Any

import pytest

from omnimarket.nodes.node_rsd_early_check_compute import runtime_rsd_observed
from omnimarket.nodes.node_rsd_early_check_compute.handlers.handler_rsd_local_check import (
    HandlerRsdLocalCheck,
)
from omnimarket.nodes.node_rsd_early_check_compute.handlers.handler_rsd_observe_rows import (
    HandlerRsdObserveRows,
)
from omnimarket.nodes.node_rsd_early_check_compute.handlers.handler_rsd_score_answers import (
    HandlerRsdScoreAnswers,
)
from omnimarket.nodes.node_rsd_early_check_compute.models.model_rsd_local_check import (
    EnumLocalCode,
)
from omnimarket.nodes.node_rsd_early_check_compute.models.model_rsd_observed import (
    EnumColumn,
    ModelAnswers,
    ModelObserveRequest,
    ModelScore,
    ModelScoreRequest,
)
from omnimarket.nodes.node_rsd_early_check_compute.services import (
    local_parse,
    local_rules,
    observation,
    scoring,
)
from omnimarket.nodes.node_rsd_early_check_compute.services.observation import (
    RowSetError,
    input_digest,
)

pytestmark = pytest.mark.unit

TICKET = """## Acceptance criteria

- [ ] AC1: the kettle whistles
- [ ] AC2: the lamp dims
"""
COMMAND = "pytest t.py"


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _yaml(body: str) -> str:
    return f'schema_version: "1.0.0"\nticket_id: OMN-1\n{body}'


BOUND = _yaml(
    "delivers: [AC1]\nrequirements:\n  - {id: r, acceptance: [{id: AC1, statement: s}]}\n"
    "dod_evidence:\n  - {id: e, binds_ac: [AC1], checks: "
    "[{check_type: test_passes, check_value: 'uv run pytest tests/t.py'}]}\n"
)
UNBOUND = _yaml(
    "delivers: [AC1]\nrequirements:\n  - {id: r, acceptance: [{id: AC1, statement: s}]}\n"
    "dod_evidence:\n  - {id: e, checks: "
    "[{check_type: test_passes, check_value: 'uv run pytest tests/t.py'}]}\n"
)


def _recorded(text: str) -> dict[str, Any]:
    return {
        "expected_ticket": "OMN-1",
        "commit": "c" * 40,
        "path": "contracts/OMN-1.yaml",
        "sha256": _sha(text),
        "text": text,
    }


def _render(text: str, **over: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "ticket_id": "OMN-1",
        "deliverable": "d",
        "digest": _sha(text),
        "text": text,
        "declared_complete": True,
    }
    values.update(over)
    return values


def _row(row_id: str, **over: Any) -> dict[str, Any]:
    control = {
        "label": "AC1",
        "command": COMMAND,
        "ran_command": COMMAND,
        "at_commit": "base-1",
        "tests_selected": 2,
        "exit_code": 1,
        "work_kind": "change",
    }
    values: dict[str, Any] = {
        "row_id": row_id,
        "papers": {
            "job_id": "j",
            "ticket_id": "OMN-1",
            "job_text": "proves: AC1\n",
            "ticket_text": TICKET,
            "ticket_revision": "rev-2",
            "base_commit": "base-1",
            "change_sensitive_labels": ["AC1"],
            "controls": [control],
        },
        "dispatch": {
            "ticket_revision": "rev-2",
            "submitted_labels": ["AC1"],
            "effective_labels": ["AC1"],
        },
        "executions": [
            {
                "label": "AC1",
                "command": COMMAND,
                "tests_executed": 2,
                "tests_failed": 1,
            }
        ],
        "renders": [_render(BOUND)],
        "recorded": _recorded(BOUND),
    }
    values.update(over)
    return values


def _green(row_id: str, **execution: Any) -> dict[str, Any]:
    row = _row(row_id)
    row["papers"]["controls"][0]["exit_code"] = 0
    row["executions"][0].update({"tests_failed": 0, **execution})
    return row


def _continued(row_id: str, approval: dict[str, str] | None) -> dict[str, Any]:
    row = _row(row_id)
    row["papers"].update(
        continued=True, pinned_head="h", continued_contract="delivers: [AC1, AC2]\n"
    )
    row["dispatch"].update(continued_head="h", narrower_approval=approval)
    return row


def _manifest(rows: list[dict[str, Any]]) -> list[dict[str, str]]:
    return [{"row_id": r["row_id"], "input_digest": input_digest(r)} for r in rows]


def _observe(
    rows: list[dict[str, Any]], manifest: list[dict[str, str]] | None = None
) -> ModelAnswers:
    request = ModelObserveRequest.model_validate(
        {"manifest": manifest or _manifest(rows), "rows": rows}
    )
    return HandlerRsdObserveRows().handle(request)


def _truth(*pairs: tuple[str, str]) -> list[dict[str, str]]:
    return [{"check": check, "value": value} for check, value in pairs]


def _join(row_id: str, **over: Any) -> dict[str, Any]:
    return {"row_id": row_id, "job_class": "good", **over}


def _score(
    rows: list[dict[str, Any]], joined: list[dict[str, Any]] | None = None
) -> ModelScore:
    answers = _observe(rows)
    request = ModelScoreRequest.model_validate(
        {
            "manifest": _manifest(rows),
            "answers": answers.model_dump(mode="json"),
            "joined": joined or [_join(r["row_id"]) for r in rows],
        }
    )
    return HandlerRsdScoreAnswers().handle(request)


def _got(rows: list[dict[str, Any]], check: str, row_id: str = "a") -> list[Any]:
    return [
        (a.phase.value, a.signal.value)
        for a in _observe(rows).answers
        if a.check == check and a.row_id == row_id
    ]


def _column(score: ModelScore, row_id: str, check: str) -> list[str]:
    return [
        r.column.value for r in score.rows if r.row_id == row_id and r.check == check
    ]


def test_early_check_counts_wholly_clean_row() -> None:
    names = ("dispatch", "control", "render", "local_scope", "local_evidence")
    done = _score(
        [_row("a")], [_join("a", truth=_truth(*[(n, "clean") for n in names]))]
    )
    for name in names:
        assert _column(done, "a", name) == ["rightly_clear"]
    assert _column(done, "a", "base_control") == ["not_judged"]
    assert done.real_stops == 0


def _examples() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    codes = {
        "live": _yaml("dod_evidence: []\n"),
        "labels": _yaml("delivers: [x, AC1, AC1]\ndod_evidence: []\n"),
        "binds": _yaml(
            "delivers: [AC1]\ndod_evidence:\n"
            "  - {id: e, binds_ac: [x], checks: [{check_type: lab_receipt}]}\n"
            "  - {id: f, delivered_by: [{label: x, change: 'r#1'}]}\n"
        ),
        "links": _yaml(
            "delivers: [AC1]\nrequirements:\n  - {id: r, acceptance: [{id: AC1}]}\n"
            "dod_evidence: []\n"
        ).replace("1.0.0", "1.1.0"),
        "linked": _yaml(
            "delivers: [AC1]\nrequirements:\n"
            "  - {id: r, acceptance: [{id: AC1, integrated: true}]}\n"
            "dod_evidence:\n  - {id: e, binds_ac: [AC1], checks: [{check_type: endpoint}]}\n"
        ).replace("1.0.0", "1.1.0"),
        "other": _yaml("dod_evidence: []\n").replace("OMN-1", "OMN-2"),
    }
    rows = [_row(name, recorded=_recorded(text)) for name, text in codes.items()]
    rows += [
        _row("a"),
        _row("none", papers=None, renders=[], recorded=None, dispatch=None),
        _green("warned"),
        _green("kept", preservation=True),
        _row("corrected", renders=[_render(UNBOUND), _render(BOUND)]),
    ]
    joined = [_join(r["row_id"]) for r in rows]
    by_id = {j["row_id"]: j for j in joined}
    by_id["a"]["truth"] = _truth(("dispatch", "fault"), ("control", "clean"))
    by_id["warned"]["truth"] = _truth(("control", "clean"), ("dispatch", "clean"))
    by_id["binds"]["truth"] = _truth(("local_evidence", "fault"))
    by_id["labels"]["truth"] = _truth(("local_scope", "clean"))
    return rows, joined


def test_early_check_counts_every_code_and_column() -> None:
    rows, joined = _examples()
    done = _score(rows, joined)
    assert {c.code for c in done.codes} >= {c.value for c in EnumLocalCode}
    assert {r.column for r in done.rows} == set(EnumColumn)
    for group in done.groups:
        assert group.eligible == sum(group.columns.values())


def test_early_check_counts_control_among_failures_is_not_green() -> None:
    assert _got([_green("a")], "control") == [("dispatch", "flag_warn")]
    assert _got([_green("a", tests_failed=1)], "control") == [("dispatch", "clear")]
    for unread in ({"tests_executed": 0}, {"tests_executed": None}):
        assert _got([_green("a", **unread)], "control") == [("dispatch", "not_judged")]
    assert _got([_green("a", preservation=True)], "control") == [("dispatch", "exempt")]


@pytest.mark.parametrize(
    ("approval", "expected"),
    [
        (None, "flag_stop"),
        ({"reason": "narrowed", "superseding_revision": "rev-2"}, "clear"),
        ({"reason": " ", "superseding_revision": "rev-2"}, "flag_stop"),
        ({"reason": "narrowed", "superseding_revision": "rev-1"}, "flag_stop"),
    ],
)
def test_early_check_counts_narrower_scope(
    approval: dict[str, str] | None, expected: str
) -> None:
    assert _got([_continued("a", approval)], "dispatch") == [("dispatch", expected)]


@pytest.mark.parametrize(
    "fact", ["ticket_revision", "submitted_labels", "effective_labels"]
)
def test_early_check_counts_missing_read_is_not_scorable(fact: str) -> None:
    row = _row("a")
    row["dispatch"][fact] = None
    assert _got([row], "dispatch") == [("dispatch", "not_scorable")]


def test_early_check_counts_pending_append_stays_unjudged() -> None:
    row = _row("a")
    row["papers"]["job_text"] = "proves: AC1, AC3\nappends-criterion: AC3\n"
    assert _got([row], "dispatch") == [("dispatch", "not_judged")]


def test_early_check_counts_correction_and_after_edit_stand_apart() -> None:
    row = _row(
        "a",
        renders=[
            _render(BOUND, declared_complete=False),
            _render(UNBOUND),
            _render(BOUND),
            _render(UNBOUND, after_edit=True),
        ],
    )
    assert _got([row], "render") == [
        ("first_render", "flag_stop"),
        ("correction", "clear"),
        ("after_edit", "flag_stop"),
    ]
    done = _score([row], [_join("a", truth=_truth(("render", "fault")))])
    assert _column(done, "a", "render") == ["caught", "truth_unknown", "truth_unknown"]


def test_early_check_counts_local_rows_keep_the_recorded_phase() -> None:
    rows = [_row("a", recorded_phase="first_render")]

    assert [
        _got(rows, check) for check in ("local_scope", "local_evidence", "base_control")
    ] == [
        [("first_render", "clear")],
        [("first_render", "clear")],
        [("first_render", "not_judged")],
    ]


def test_early_check_counts_no_complete_render_is_not_scorable() -> None:
    row = _row("a", renders=[_render(BOUND, declared_complete=False)])
    assert _got([row], "render") == [("first_render", "not_scorable")]
    altered = _row("a", renders=[_render(BOUND, digest="0" * 64)])
    assert _got([altered], "render") == [("first_render", "not_scorable")]


def test_early_check_counts_inputs_apart_from_rows() -> None:
    done = _score([_row("a"), _row("b")])
    assert (done.rows_total, done.distinct_inputs_total) == (2, 1)
    group = next(g for g in done.groups if g.check == "dispatch")
    assert (group.eligible, group.distinct_inputs) == (2, 1)


def test_early_check_counts_an_input_row_with_a_class_is_refused() -> None:
    with pytest.raises(ValueError, match="job_class"):
        _observe([_row("a", job_class="good")])


@pytest.mark.parametrize(
    ("rows", "listed", "message"),
    [
        (("a",), ("a", "b"), "row missing from rows: b"),
        (("a", "b"), ("a",), "unknown row in rows: b"),
        (("a", "a"), ("a",), "doubled row in rows: a"),
        (("a",), ("a", "a"), "doubled row in manifest: a"),
    ],
)
def test_early_check_counts_row_set_ends_the_run_with_the_name(
    rows: tuple[str, ...], listed: tuple[str, ...], message: str
) -> None:
    with pytest.raises(RowSetError, match=message):
        _observe([_row(r) for r in rows], _manifest([_row(r) for r in listed]))


def test_early_check_counts_altered_input_and_answers_end_the_run() -> None:
    manifest = _manifest([_row("a")])
    with pytest.raises(RowSetError, match="input digest differs in rows: a"):
        _observe([_green("a")], manifest)
    answers = _observe([_row("a")]).model_dump(mode="json")
    answers["answers"][0]["signal"] = "flag_stop"
    request = ModelScoreRequest.model_validate(
        {"manifest": manifest, "answers": answers, "joined": [_join("a")]}
    )
    with pytest.raises(RowSetError, match="frozen digest"):
        HandlerRsdScoreAnswers().handle(request)


def test_early_check_counts_command_prints_and_refuses(
    capsys: pytest.CaptureFixture[str],
) -> None:
    rows = [_row("a")]
    body = {"manifest": _manifest(rows), "rows": rows}
    handlers = (
        HandlerRsdLocalCheck(),
        HandlerRsdObserveRows(),
        HandlerRsdScoreAnswers(),
    )
    assert runtime_rsd_observed.run("answers", json.dumps(body), *handlers) == 0
    answers = json.loads(capsys.readouterr().out)
    scored = {"manifest": body["manifest"], "answers": answers, "joined": []}
    assert runtime_rsd_observed.run("score", json.dumps(scored), *handlers) == 2
    assert "row missing from joined rows: a" in capsys.readouterr().err


# --- wrong versions -----------------------------------------------------------------------


def _case_absent_delivers() -> None:
    row = _row("a", recorded=_recorded(_yaml("dod_evidence: []\n")))
    assert _got([row], "local_scope") == [("dispatch", "not_judged")]


def _case_repeated_reference() -> None:
    text = _yaml(
        "delivers: [AC1]\ndod_evidence:\n  - {id: e, binds_ac: [AC1]}\n"
        "  - {id: f, binds_ac: [AC1]}\n"
    )
    assert _got([_row("a", recorded=_recorded(text))], "local_scope") == [
        ("dispatch", "clear")
    ]


def _case_null() -> None:
    text = _yaml("delivers: [AC1]\ndod_evidence:\n  - {id: e, binds_ac: null}\n")
    assert _got([_row("a", recorded=_recorded(text))], "local_evidence") == [
        ("dispatch", "not_scorable")
    ]


def _case_forbidden_kind() -> None:
    text = _yaml(
        "delivers: [AC1]\ndod_evidence:\n"
        "  - {id: e, binds_ac: [AC1], checks: [{check_type: lab_receipt}]}\n"
    )
    assert _got([_row("a", recorded=_recorded(text))], "local_evidence") == [
        ("dispatch", "flag_stop")
    ]


def _case_carry() -> None:
    text = _yaml(
        "delivers: [AC1]\nrequirements:\n"
        "  - {id: r, acceptance: [{id: AC1, integrated: true}]}\n"
        "dod_evidence:\n  - {id: e, delivered_by: [{label: AC1, change: 'r#1'}], "
        "checks: [{check_type: endpoint}]}\n"
    ).replace("1.0.0", "1.1.0")
    assert _got([_row("a", recorded=_recorded(text))], "local_evidence") == [
        ("dispatch", "flag_stop")
    ]


def _case_class() -> None:
    truth = _truth(("dispatch", "clean"))
    for job_class in ("good", "mismatch"):
        done = _score([_row("a")], [_join("a", job_class=job_class, truth=truth)])
        assert _column(done, "a", "dispatch") == ["rightly_clear"]


def _case_dropped_row() -> None:
    with pytest.raises(RowSetError, match="row missing from rows: b"):
        _observe([_row("a")], _manifest([_row("a"), _row("b")]))


def _case_row_not_in_manifest() -> None:
    with pytest.raises(RowSetError, match="unknown row in rows: b"):
        _observe([_row("a"), _row("b")], _manifest([_row("a")]))


def _case_unknown_truth() -> None:
    assert _column(_score([_row("a")]), "a", "dispatch") == ["truth_unknown"]


def _case_among_failures() -> None:
    assert _got([_green("a", tests_failed=1)], "control") == [("dispatch", "clear")]


def _case_swapped() -> None:
    done = _score(
        [_row("a"), _row("b")],
        [
            _join("a", job_class="good", original_stop="none"),
            _join("b", job_class="mismatch", original_stop="hook"),
        ],
    )
    assert {(r.row_id, r.job_class, r.original_stop) for r in done.rows} == {
        ("a", "good", "none"),
        ("b", "mismatch", "hook"),
    }


def _case_after_edit() -> None:
    row = _row("a", renders=[_render(UNBOUND, after_edit=True)])
    assert _got([row], "render") == [
        ("first_render", "not_scorable"),
        ("after_edit", "flag_stop"),
    ]


def _case_unapproved() -> None:
    approval = {"reason": "narrowed", "superseding_revision": "rev-1"}
    assert _got([_continued("a", approval)], "dispatch") == [("dispatch", "flag_stop")]


_scope = local_rules.scope_codes
_item = local_parse._item
_header = local_rules.read_header
_match = observation.match_rows
_renders = observation.render_answers
_column_of = scoring.column_of


def _empty_success(delivers: tuple[str, ...] | None) -> set[EnumLocalCode]:
    return _scope(delivers) if delivers else {EnumLocalCode.DISTINCT_SCOPE}


def _references_as_definitions(document: dict[Any, Any]) -> Any:
    header = _header(document)
    bound = tuple(
        x for item in document["dod_evidence"] for x in item.get("binds_ac") or []
    )
    return header.model_copy(update={"delivers": (header.delivers or ()) + bound})


def _null_omitted(item: dict[Any, Any]) -> Any:
    return _item({k: v for k, v in item.items() if v is not None})


def _carry_binds(item: dict[Any, Any]) -> Any:
    found = _item(item)
    both = (*(found.binds_ac or ()), *found.delivered_by)
    return found.model_copy(update={"binds_ac": both})


def _class_leaks(answer: Any, truth_row: Any) -> Any:
    return "flag_stop" if truth_row.job_class == "mismatch" else answer.signal


def _one_way(expected: Any, given: Any, what: str) -> None:
    _match([e for e in expected if e in given], given, what)


def _other_way(expected: Any, given: Any, what: str) -> None:
    _match(expected, [g for g in given if g in expected], what)


def _unknown_is_right(signal: Any, truth: Any) -> Any:
    return _column_of(signal, "clean" if truth == "unknown" else truth)


def _any_pass_is_green(ran: Any) -> bool:
    return False


def _swap(rows: Any) -> dict[str, Any]:
    ids = [r.row_id for r in rows]
    return dict(zip(ids, reversed(rows), strict=True))


def _edits_at_start(row: Any) -> Any:
    renders = tuple(r.model_copy(update={"after_edit": False}) for r in row.renders)
    return _renders(row.model_copy(update={"renders": renders}))


class _AnyRevision(str):
    def __eq__(self, other: object) -> bool:
        return True

    __hash__ = str.__hash__


def _any_approval(row: Any) -> Any:
    approval = row.dispatch.narrower_approval.model_copy(
        update={"superseding_revision": _AnyRevision()}
    )
    dispatch = row.dispatch.model_copy(update={"narrower_approval": approval})
    return _dispatch(row.model_copy(update={"dispatch": dispatch}))


_dispatch = observation.dispatch_answer

WRONG: list[tuple[str, object, str, Callable[..., Any], Callable[[], None]]] = [
    ("absent-is-empty", local_rules, "scope_codes", _empty_success, _case_absent_delivers),
    ("reference-is-definition", local_rules, "read_header", _references_as_definitions, _case_repeated_reference),
    ("null-is-omitted", local_parse, "_item", _null_omitted, _case_null),
    ("forbidden-is-proof", local_rules, "BINDS_AC_CHECK_TYPES", frozenset(local_parse.EnumDodCheckType), _case_forbidden_kind),
    ("carry-is-integration", local_parse, "_item", _carry_binds, _case_carry),
    ("class-changes-verdict", scoring, "signal_of", _class_leaks, _case_class),
    ("dropped-row", observation, "match_rows", _one_way, _case_dropped_row),
    ("row-not-in-manifest", observation, "match_rows", _other_way, _case_row_not_in_manifest),
    ("unknown-truth-right", scoring, "column_of", _unknown_is_right, _case_unknown_truth),
    ("one-pass-is-green", observation, "not_green", _any_pass_is_green, _case_among_failures),
    ("class-stop-swapped", scoring, "joined_by_id", _swap, _case_swapped),
    ("after-edit-at-start", observation, "render_answers", _edits_at_start, _case_after_edit),
    ("unapproved-narrower", observation, "dispatch_answer", _any_approval, _case_unapproved),
]  # fmt: skip


@pytest.mark.parametrize(
    ("module", "name", "wrong", "case"),
    [entry[1:] for entry in WRONG],
    ids=[entry[0] for entry in WRONG],
)
def test_early_check_counts_wrong_version_is_refused(
    monkeypatch: pytest.MonkeyPatch,
    module: object,
    name: str,
    wrong: Any,
    case: Callable[[], None],
) -> None:
    case()
    monkeypatch.setattr(module, name, wrong)
    assert getattr(module, name) is wrong
    with pytest.raises((AssertionError, pytest.fail.Exception)):
        case()
