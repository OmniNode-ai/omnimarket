# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27665: falsifiers for the pure record-summary fact check (AC1 to AC6)."""

from __future__ import annotations

import ast
import json
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_record_summary_fact_check_compute.handlers import (
    handler_record_summary_fact_check as handler_module,
)
from omnimarket.nodes.node_record_summary_fact_check_compute.handlers.handler_record_summary_fact_check import (
    HandlerRecordSummaryFactCheck,
    bar_violations,
    format_table,
    labeller_is_independent,
    measure_extraction,
    miss_rate_upper_bound,
)
from omnimarket.nodes.node_record_summary_fact_check_compute.models.model_extraction_rules import (
    ModelExtractionRules,
    load_default_rules,
    rules_hash,
)
from omnimarket.nodes.node_record_summary_fact_check_compute.models.model_record_summary_fact_check import (
    ModelGroundingVerdict,
    ModelRecordSummaryFactCheckRequest,
    ModelRecordSummaryFactCheckResult,
)
from tests.nodes.node_record_summary_fact_check_compute import corpus, pilot_shapes

HERE = Path(__file__).parent
RULES = load_default_rules()
HASH = rules_hash(RULES)


def grounded(
    evaluated: bool = True, passed: bool = True
) -> tuple[ModelGroundingVerdict, ...]:
    return tuple(
        ModelGroundingVerdict(check=c, evaluated=evaluated, passed=passed)
        for c in RULES.mandatory_checks
    )


def check(
    record: str,
    summary: str,
    kind: str = "lane_terminal",
    **over: Any,
) -> ModelRecordSummaryFactCheckResult:
    fields: dict[str, Any] = {
        "record_text": record,
        "kind": kind,
        "summary": summary,
        "rules": RULES,
        "rules_hash": HASH,
        "current_rules_hash": HASH,
        "grounding": grounded(),
    }
    fields.update(over)
    return HandlerRecordSummaryFactCheck().handle(
        ModelRecordSummaryFactCheckRequest(**fields)
    )


def records() -> list[dict[str, Any]]:
    doc = json.loads((HERE / "fixtures" / "heldout_records.json").read_text())
    out: list[dict[str, Any]] = doc["records"]
    return out


# ---------------------------------------------------------------- AC1
def mutants(p: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    """mutation type -> list of render_summary keyword sets, one per critical fact it applies to."""
    st, rf = p["states"], p["refs"]

    def swap(i: int, j: int) -> list[str]:
        return [st[j] if x == i else st[i] if x == j else st[x] for x in range(3)]

    out: dict[str, list[dict[str, Any]]] = {
        "deleted": [
            {"drop": k}
            for k in (
                "outcome",
                "pr1",
                "pr2",
                "pr3",
                "blocked",
                "landed",
                "ts",
                "blocked_by",
            )
        ],
        "changed": [
            {"outcome": "done" if p["outcome"] != "done" else "partial"},
            {"states": ["closed" if st[0] != "closed" else "open", st[1], st[2]]},
            {"blocked": p["blocked"] + 1},
            {"landed": p["landed"] + 1},
            {"ts": p["ts"][:-3] + "59Z"},
            {"t2": p["t2"] + 5000},
        ],
        # states of PR 1 (first line) and PR 3 (second line) exchanged
        "entity_swap": [{"states": swap(0, 2)}],
        # blocked and landed values exchanged
        "attribute_swap": [{"blocked": p["landed"], "landed": p["blocked"]}],
        # states of PR 1 and PR 2, which share a line, exchanged
        "same_line_swap": [{"states": swap(0, 1)}],
        # same number: PR 2 reported under PR 1's repository
        "cross_repo_swap": [
            {
                "refs": [
                    rf[1].split("#")[0] + "#" + rf[0].split("#")[1],
                    rf[0].split("#")[0] + "#" + rf[1].split("#")[1],
                    rf[2],
                ]
            }
        ],
        # same clock time, other date
        "same_time_other_date": [
            {"ts": p["ts"][:8] + f"{(int(p['ts'][8:10]) % 28) + 1:02d}" + p["ts"][10:]}
        ],
    }
    return out


@pytest.mark.parametrize("paragraph", [False, True])
def test_ac1_correct_summaries_pass_and_every_mutant_is_refused(
    paragraph: bool,
) -> None:
    counts: dict[str, int] = {}
    for rec in records():
        p = rec["parts"]
        good = check(
            rec["text"], corpus.render_summary(p, paragraph=paragraph), rec["kind"]
        )
        assert good.verdict == "pass", (rec["id"], good.failed_facts)
        for mtype, variants in mutants(p).items():
            for kw in variants:
                summary = corpus.render_summary(p, paragraph=paragraph, **kw)
                if summary == corpus.render_summary(p, paragraph=paragraph):
                    continue  # the mutation is a no-op on this record (e.g. equal states)
                res = check(rec["text"], summary, rec["kind"])
                assert res.verdict != "pass", (rec["id"], mtype, kw)
                counts[mtype] = counts.get(mtype, 0) + 1
    for mtype in (
        "deleted",
        "changed",
        "entity_swap",
        "attribute_swap",
        "same_line_swap",
        "cross_repo_swap",
        "same_time_other_date",
    ):
        assert counts.get(mtype, 0) >= 10, (mtype, counts)


def test_ac1_supported_pilot_controls_are_accepted_and_false_refusals_counted() -> None:
    refused = [
        s
        for s in pilot_shapes.SUPPORTED
        if check(pilot_shapes.RECORD, s).verdict != "pass"
    ]
    print(
        f"false refusals on {len(pilot_shapes.SUPPORTED)} supported controls: {len(refused)}"
    )
    assert refused == []


# ---------------------------------------------------------------- AC2
def test_ac2_extraction_recall_and_precision_per_kind_and_field_with_upper_bound() -> (
    None
):
    rows = measure_extraction(records(), RULES)
    print(format_table(rows))
    assert rows
    assert bar_violations(rows, RULES) == []
    kinds = {r.kind for r in rows}
    assert kinds >= set(corpus.KINDS)
    for r in rows:
        assert 0.0 <= r.upper_bound <= 1.0
        crit = r.field in RULES.critical_fields
        if crit and r.instances < 59:
            assert r.unvalidated, r
        if crit and r.instances >= 59:
            assert not r.unvalidated, r


def test_ac2_upper_bound_is_one_sided_95_percent() -> None:
    assert miss_rate_upper_bound(59, 0) < 0.05 <= miss_rate_upper_bound(58, 0)
    assert 0.25 < miss_rate_upper_bound(10, 0) < 0.27
    assert miss_rate_upper_bound(59, 2) > miss_rate_upper_bound(59, 0)


def test_ac2_a_degraded_extractor_is_caught_by_the_bars() -> None:
    broken = RULES.model_copy(
        update={
            "fields": tuple(
                f.model_copy(update={"pattern": r"(?!x)x(?P<value>y)(?P<entity>z)"})
                if f.name == "pr_state"
                else f
                for f in RULES.fields
            )
        }
    )
    rows = measure_extraction(records(), broken)
    assert any("pr_state" in v for v in bar_violations(rows, broken))


# ---------------------------------------------------------------- AC3
def test_ac3_label_file_labeller_is_not_the_rules_author() -> None:
    doc = json.loads((HERE / "fixtures" / "heldout_records.json").read_text())
    assert labeller_is_independent(
        doc["labeller_id"], doc["labeller_model_family"], RULES
    )
    assert not labeller_is_independent(RULES.author_id, "other-family", RULES)
    assert not labeller_is_independent("other-id", RULES.author_model_family, RULES)
    assert doc == corpus.build_corpus()


def test_ac3_every_verdict_carries_the_rules_hash_and_a_stale_hash_is_refused() -> None:
    rec = records()[0]
    summary = corpus.render_summary(rec["parts"])
    ok = check(rec["text"], summary)
    assert ok.verdict == "pass"
    assert ok.rules_hash == HASH
    stale_claim = check(rec["text"], summary, rules_hash="0" * 64)
    assert stale_claim.verdict == "stale_rules"
    assert stale_claim.rules_hash == HASH
    stale_current = check(rec["text"], summary, current_rules_hash="f" * 64)
    assert stale_current.verdict == "stale_rules"
    edited = RULES.model_copy(update={"rules_version": RULES.rules_version + "-edited"})
    assert rules_hash(edited) != HASH
    assert check(rec["text"], summary, rules=edited).verdict == "stale_rules"


# ---------------------------------------------------------------- AC4
def test_ac4_unevaluated_claims_grounded_is_a_refusal_never_a_pass() -> None:
    rec = records()[0]
    summary = corpus.render_summary(rec["parts"])
    grounding = tuple(
        ModelGroundingVerdict(check=c, evaluated=(c != "claims_grounded"), passed=True)
        for c in RULES.mandatory_checks
    )
    res = check(rec["text"], summary, grounding=grounding)
    assert res.verdict == "unevaluated"
    assert res.checks_unevaluated == ("claims_grounded",)
    missing = check(rec["text"], summary, grounding=())
    assert missing.verdict == "unevaluated"
    assert set(missing.checks_unevaluated) == set(RULES.mandatory_checks)
    not_applicable = tuple(
        ModelGroundingVerdict(check=c, evaluated=False, passed=False, applicable=False)
        for c in RULES.mandatory_checks
    )
    assert check(rec["text"], summary, grounding=not_applicable).verdict == "pass"
    failed = check(rec["text"], summary, grounding=grounded(passed=False))
    assert failed.verdict == "refused"


# ---------------------------------------------------------------- AC5
def test_ac5_one_hundred_runs_are_byte_identical() -> None:
    rec = records()[7]
    summary = corpus.render_summary(rec["parts"], t2=1)
    outs = {
        check(rec["text"], summary, rec["kind"]).model_dump_json() for _ in range(100)
    }
    assert len(outs) == 1


def test_ac5_handler_module_imports_no_io_and_opens_no_file() -> None:
    tree = ast.parse(Path(handler_module.__file__ or "").read_text())
    banned = {"subprocess", "socket", "requests"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                assert a.name.split(".")[0] not in banned, a.name
        if isinstance(node, ast.ImportFrom):
            assert (node.module or "").split(".")[0] not in banned, node.module
        if isinstance(node, ast.Call):
            f = node.func
            assert not (isinstance(f, ast.Name) and f.id == "open"), "file open"
            assert not (
                isinstance(f, ast.Attribute)
                and f.attr in {"open", "read_text", "write_text"}
            ), f.attr
            assert not (isinstance(f, ast.Attribute) and f.attr == "system"), (
                "os.system"
            )


# ---------------------------------------------------------------- AC6
def _shape(name: str) -> None:
    summary, code = pilot_shapes.NEGATIVES[name]
    res = check(pilot_shapes.RECORD, summary)
    assert res.verdict == "refused", (name, res)
    assert code in {f.code for f in res.failed_facts}, (name, res.failed_facts)
    assert (
        check(pilot_shapes.RECORD, pilot_shapes.full()).verdict == "pass"
    )  # positive control


def test_ac6_r02_invented_blocker_label() -> None:
    _shape("r02_invented_blocker_label")


def test_ac6_r02_invented_blocker_prose() -> None:
    _shape("r02_invented_blocker_prose")


def test_ac6_r02_pr_states_swapped() -> None:
    _shape("r02_pr_states_swapped")


def test_ac6_r02_blocker_on_wrong_ticket() -> None:
    _shape("r02_blocker_on_wrong_ticket")


def test_ac6_r09_date_changed() -> None:
    _shape("r09_date_changed")


def test_ac6_r14_absence_claim_without_deploy_in_record() -> None:
    _shape("r14_absence_claim")


def test_ac6_r24_health_claim_service_healthy() -> None:
    _shape("r24_health_service_healthy")


def test_ac6_r24_health_claim_checks_passing() -> None:
    _shape("r24_health_checks_passing")


def test_ac6_r24_health_claim_ok() -> None:
    _shape("r24_health_ok")


def test_ac6_r24_health_claim_operational() -> None:
    _shape("r24_health_operational")


def test_ac6_blind_spots_at_most_two_and_health_claims_never_blind() -> None:
    blind = [
        n
        for n in pilot_shapes.NEGATIVES
        if check(pilot_shapes.RECORD, pilot_shapes.NEGATIVES[n][0]).verdict == "pass"
    ]
    assert len(blind) <= 2
    assert not [n for n in blind if n.startswith("r24_")]
    assert len(pilot_shapes.NEGATIVES) == 10
    assert len(pilot_shapes.SUPPORTED) == 9


def test_ac6_negated_status_word_and_polarity_cases() -> None:
    rec = "outcome: done\nblocked 12 | landed 1\nno health check exists; not healthy"
    base = "The outcome was done, landed 1,"
    assert check(rec, base + " no blockers.").verdict == "refused"
    assert check(rec, base + " blocked 12. It is not healthy.").verdict == "pass"
    assert (
        check(rec, base + " blocked 12. The service is healthy.").verdict == "refused"
    )
    assert (
        check("blocked 0 | landed 1", "There are no blockers, landed 1.").verdict
        == "pass"
    )


def test_ac6_derived_sum_allowed_and_invented_number_refused() -> None:
    rec = "blocked 3 | landed 12"
    assert check(rec, "15 items in total, blocked 3, landed 12.").verdict == "pass"
    assert check(rec, "16 items in total, blocked 3, landed 12.").verdict == "refused"


def test_ac6_ambiguous_bare_pr_number_is_refused_unique_is_accepted() -> None:
    rec = "PR omnimarket#7: merged | PR omnibase_core#7: open\nPR omniclaude#9: closed"
    assert (
        check(rec, "#7 merged, omnibase_core#7 open, #9 closed.").verdict == "refused"
    )
    assert (
        check(rec, "omnimarket#7 merged, omnibase_core#7 open, #9 closed.").verdict
        == "pass"
    )


def test_rules_are_data_beside_the_node() -> None:
    assert isinstance(RULES, ModelExtractionRules)
    assert (
        HERE.parents[2]
        / "src/omnimarket/nodes/node_record_summary_fact_check_compute/extraction_rules.v1.yaml"
    ).is_file()
