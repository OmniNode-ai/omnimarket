# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A give-back names its failed checks, and a timeout names its time limit."""

import logging
from uuid import UUID

import pytest
from omnibase_core.models.delegation.wire import (
    ModelQualityGateInput,
    ModelQualityGateIntent,
)

from omnimarket.models.delegation.wire.model_delegate_skill_terminal_projection import (
    ModelDelegateSkillTerminalProjection,
)
from omnimarket.models.delegation.wire.model_quality_gate import (
    ModelQualityGateResult,
    ModelQualityRuleEvaluation,
)
from omnimarket.nodes.node_delegation_orchestrator.handlers.handler_delegation_workflow import (
    HandlerDelegationWorkflow,
)
from omnimarket.nodes.node_delegation_orchestrator.quality_bar_authority import (
    RequiredBarAuthority,
)
from omnimarket.nodes.node_delegation_quality_gate_reducer.handlers.handler_quality_gate_intent import (
    HandlerQualityGateIntent,
)
from omnimarket.nodes.node_work_ledger_delegation_mirror import (
    HandlerWorkLedgerDelegationMirror,
)

pytestmark = pytest.mark.unit

RUN = UUID("6dd0aa7a-a16e-497c-9e35-83a46cda6404")
ANSWER = "I cannot help with that request. SECRET-ANSWER-TEXT"


def _cells(**fields: object) -> list[str]:
    terminal = ModelDelegateSkillTerminalProjection.from_payload(
        {"correlation_id": RUN, "task_type": "document", **fields}
    )
    return HandlerWorkLedgerDelegationMirror().handle(terminal).rows.split(" | ")


def _evaluation(rule: str, *, passed: bool) -> dict[str, object]:
    return {
        "rule": rule,
        "enforcement": "blocking",
        "passed": passed,
        "detail": None if passed else f"REFUSAL: {ANSWER}",
    }


def _attempt(**gate: object) -> dict[str, object]:
    return {
        "tier": "local",
        "backend_id": "local",
        "model_id": "lab-model",
        "quality_gate_passed": False,
        "gate_record": {
            "record_key": f"{RUN}:0",
            "correlation_id": str(RUN),
            "attempt_index": 0,
            "task_type": "document",
            "passed": False,
            "fail_category": "fail_heuristic",
            "quality_score": 0.0,
            "deciding_rule": "heuristic_veto",
            **gate,
        },
    }


def test_mirror_names_failed_checks_from_rule_evaluations() -> None:
    cells = _cells(
        status="failed",
        terminal_failure_cause="returned_to_caller",
        rule_evaluations=[
            _evaluation("accurate", passed=False),
            _evaluation("concise", passed=True),
            _evaluation("no_refusal", passed=False),
        ],
    )
    assert "failed_checks=accurate,no_refusal" in cells
    assert "SECRET" not in " | ".join(cells)


def test_mirror_names_failed_checks_from_the_last_refused_attempt() -> None:
    cells = _cells(
        status="failed",
        terminal_failure_cause="returned_to_caller",
        attempts=[_attempt(checks_failed=["accurate"])],
    )
    assert "failed_checks=accurate" in cells


def test_mirror_names_failed_checks_by_reason_category_only() -> None:
    cells = _cells(
        status="failed",
        quality_gates_failed=[
            f"REFUSAL: detected refusal phrases: {ANSWER}",
            f"TASK_MISMATCH: {ANSWER}",
            f"free text {ANSWER}",
        ],
    )
    assert "failed_checks=REFUSAL,TASK_MISMATCH" in cells
    assert "SECRET" not in " | ".join(cells)


@pytest.mark.parametrize(
    "rule", [f"must say {ANSWER}", "SECRET\n", "SECRET" * 14, "1SECRET"]
)
@pytest.mark.parametrize("recorded", [True, False])
def test_mirror_names_failed_checks_omits_a_rule_that_is_not_a_name(
    rule: str, recorded: bool
) -> None:
    fields: dict[str, object] = (
        {"attempts": [_attempt(checks_failed=[rule])]}
        if recorded
        else {"rule_evaluations": [_evaluation(rule, passed=False)]}
    )
    cells = _cells(status="failed", **fields)
    assert not any(cell.startswith("failed_checks=") for cell in cells)
    assert "SECRET" not in " | ".join(cells)


@pytest.mark.parametrize(
    "fields",
    [
        {"status": "failed"},
        {"status": "timeout"},
        {
            "status": "completed",
            "quality_gate_passed": True,
            "rule_evaluations": [_evaluation("concise", passed=False)],
        },
    ],
)
def test_mirror_names_failed_checks_leaves_a_record_without_names_alone(
    fields: dict[str, object],
) -> None:
    cells = _cells(**fields)
    assert not any(
        cell.startswith(("failed_checks=", "time_limit_seconds=")) for cell in cells
    )


def test_mirror_names_failed_checks_and_the_time_limit_on_a_timeout() -> None:
    cells = _cells(
        status="timeout",
        budget_evidence={
            "requested_timeout_seconds": 180,
            "task_class_timeout_ceiling_seconds": 240,
            "execution_timeout_seconds": 180,
            "terminal_delivery_margin_seconds": 30,
            "ceiling_source": "packaged",
        },
    )
    assert "time_limit_seconds=180" in cells


def _timed_out_attempt(limit: str) -> dict[str, object]:
    return {
        "tier": "local",
        "backend_id": "local",
        "model_id": "lab-model",
        "quality_gate_passed": False,
        "failure_class": "timeout",
        "error_message": "Inference call exceeded its total deadline: provider call "
        f"timed out after 180.001s against a resolved timeout of {limit} {ANSWER}",
    }


BUDGET = {
    "requested_timeout_seconds": None,
    "task_class_timeout_ceiling_seconds": 540,
    "execution_timeout_seconds": 540,
    "terminal_delivery_margin_seconds": 60,
    "ceiling_source": "packaged",
}


@pytest.mark.parametrize("cause", ["timeout", None])
def test_mirror_names_the_provider_limit_of_a_run_that_failed_on_it(
    cause: str | None,
) -> None:
    cells = _cells(
        status="failed",
        terminal_failure_cause=cause,
        attempts=[_timed_out_attempt("180.000s")],
        budget_evidence=BUDGET,
    )
    assert "reason=timeout" in cells
    assert "provider_time_limit_seconds=180" in cells
    # The request limit did not end this run, so it is not named as its limit.
    assert not any(cell.startswith("time_limit_seconds=") for cell in cells)
    assert "SECRET" not in " | ".join(cells)


def test_mirror_names_the_request_limit_of_a_failed_timeout_without_a_provider_limit() -> (
    None
):
    cells = _cells(
        status="failed", terminal_failure_cause="timeout", budget_evidence=BUDGET
    )
    assert "time_limit_seconds=540" in cells


def test_mirror_names_no_limit_on_a_failure_that_is_not_a_timeout() -> None:
    cells = _cells(
        status="failed",
        terminal_failure_cause="returned_to_caller",
        attempts=[_timed_out_attempt("180.000s")],
        budget_evidence=BUDGET,
    )
    assert not any("time_limit_seconds=" in cell for cell in cells)


def test_mirror_names_failed_checks_in_the_gate_log_line(
    caplog: pytest.LogCaptureFixture,
) -> None:
    intent = ModelQualityGateIntent(
        payload=ModelQualityGateInput(
            correlation_id=RUN, task_type="research", llm_response_content=ANSWER
        )
    )
    with caplog.at_level(logging.INFO):
        result = HandlerQualityGateIntent().handle(intent)
    line = next(
        record.getMessage()
        for record in caplog.records
        if "HandlerQualityGateIntent resolved" in record.getMessage()
    )
    assert result.passed is False
    assert f"fail_category={result.fail_category}" in line
    assert "failed_checks=" in line
    assert "failed_checks=-" not in line
    assert "SECRET" not in line


def test_mirror_names_failed_checks_of_a_repeated_floor_give_back() -> None:
    """The service's own give-back carries the rule names only in this reason."""
    cells = _cells(
        status="failed",
        terminal_failure_cause="returned_to_caller",
        quality_gates_failed=[
            "repeated_deterministic_floor: task_class=code_generation; "
            "review task classification; "
            "failed_rules=code_artifact_present,compiles_without_errors"
        ],
    )
    assert "failed_checks=code_artifact_present,compiles_without_errors" in cells


@pytest.mark.parametrize(
    "quoted",
    [
        "failed_rules=SECRET-ANSWER-TEXT",
        "repeated_deterministic_floor: a; failed_rules=SECRET-ANSWER-TEXT",
        "acceptance_criteria_failed: a deciding_rules=SECRET-ANSWER-TEXT",
        "rubric_failed: SECRET-ANSWER-TEXT",
        "SECRET: a",
    ],
)
def test_mirror_names_failed_checks_reads_rule_names_from_that_reason_only(
    quoted: str,
) -> None:
    """A gate reason can quote an answer about this very wording."""
    cells = _cells(status="failed", quality_gates_failed=[f"MALFORMED: {quoted}"])
    assert "failed_checks=MALFORMED" in cells
    assert "SECRET" not in " | ".join(cells)


@pytest.mark.parametrize(
    ("label", "fail_category", "score", "pre_filter_rejected"),
    [
        ("rubric_failed", "rubric_failed", 0.4, False),
        ("pre_filter_rejected", "fail_deterministic", 0.4, True),
        ("score_below_required_bar", "fail_heuristic", 0.4, False),
        ("acceptance_criteria_failed", "fail_heuristic", 0.9, False),
    ],
)
def test_mirror_names_failed_checks_of_every_orchestrator_give_back_reason(
    label: str, fail_category: str, score: float, pre_filter_rejected: bool
) -> None:
    """The orchestrator's own wording, whichever label it opens with."""
    reason = HandlerDelegationWorkflow._score_vs_bar_reason(
        ModelQualityGateResult(
            correlation_id=RUN,
            passed=False,
            quality_score=score,
            fail_category=fail_category,
            failure_reasons=(
                f"MALFORMED: {ANSWER}; deciding_rules=SECRET-ANSWER-TEXT",
            ),
            rule_evaluations=tuple(
                ModelQualityRuleEvaluation(**_evaluation(rule, passed=False))
                for rule in ("accurate", "no_refusal")
            ),
        ),
        RequiredBarAuthority(
            required_bar=0.85,
            authority_source="task_class:document",
            score_source="quality_gate_graded_score",
        ),
        pre_filter_rejected=pre_filter_rejected,
    )
    assert reason.startswith(f"{label}: ")

    cells = _cells(status="failed", quality_gates_failed=[reason])

    assert "failed_checks=accurate,no_refusal" in cells
    assert "SECRET" not in " | ".join(cells)


@pytest.mark.parametrize(
    "reason",
    [
        # no deciding rules of its own: nothing past the failures part counts
        "acceptance_criteria_failed: actual_score=0.900; "
        "failures=deciding_rules=SECRET-ANSWER-TEXT",
        "acceptance_criteria_failed: actual_score=0.900; "
        "failures=x deciding_rules=SECRET-ANSWER-TEXT; failures=y",
        # not one of the orchestrator's labels
        "provider said: actual_score=0.900 deciding_rules=SECRET-ANSWER-TEXT",
        "free text pre_filter_rejected: deciding_rules=SECRET-ANSWER-TEXT",
        "pre_filter_rejected:a deciding_rules=SECRET-ANSWER-TEXT",
        "pre_filter_rejected: a_deciding_rules=SECRET-ANSWER-TEXT",
        "pre_filter_rejected: a deciding_rules=a rule deciding_rules=SECRET-ANSWER-TEXT",
        # a text that quotes the repeated-floor reason, or runs on after it
        "free text repeated_deterministic_floor: a; failed_rules=SECRET-ANSWER-TEXT",
        "repeated_deterministic_floor: a; failed_rules=SECRET-ANSWER-TEXT and more",
        "repeated_deterministic_floor: a; failed_rules=SECRET-ANSWER-TEXT\n",
        "repeated_deterministic_floor: a\n; failed_rules=SECRET-ANSWER-TEXT",
        "repeated_deterministic_floor: a; failed_rules=SECRET-ANSWER-TEXT;",
        "repeated_deterministic_floor: a; failed_rules=SECRET-ANSWER-TEXT,and more",
        # a category that does not open the reason, or is not closed by a colon
        "free text SECRET: MALFORMED",
        "SECRET MALFORMED",
    ],
)
def test_mirror_names_failed_checks_never_reads_rules_from_answer_text(
    reason: str,
) -> None:
    cells = _cells(status="failed", quality_gates_failed=[reason])

    assert not any(cell.startswith("failed_checks=") for cell in cells)
    assert "SECRET" not in " | ".join(cells)


def test_mirror_names_failed_checks_omits_a_listed_rule_that_is_not_a_name() -> None:
    """A caller's own criterion is a sentence; the orchestrator lists it beside its rules."""
    cells = _cells(
        status="failed",
        quality_gates_failed=[
            "acceptance_criteria_failed: actual_score=0.900 "
            f"deciding_rules=accurate,must say {ANSWER}; failures=x"
        ],
    )
    assert "failed_checks=accurate" in cells
    assert "SECRET" not in " | ".join(cells)


@pytest.mark.parametrize(
    "ceiling",
    [
        (),
        (
            "above_measured_correct_ceiling: input 9000 tokens > lab research "
            "ceiling 8169 (overlay key a.b.c); scorer FAIL",
        ),
    ],
)
@pytest.mark.parametrize(
    "field", ["quality_gates_failed", "failed_acceptance_criteria"]
)
def test_mirror_names_failed_checks_of_a_scorer_refusal(
    ceiling: tuple[str, ...], field: str
) -> None:
    """The class scorer names each criterion in a reason of its own."""
    cells = _cells(
        status="failed",
        terminal_failure_cause="returned_to_caller",
        **{
            field: [
                *ceiling,
                "rubric_failed: cites_sources",
                "rubric_failed: claims_traceable",
            ]
        },
    )
    assert "failed_checks=cites_sources,claims_traceable" in cells


def test_mirror_names_failed_checks_of_a_scorer_refusal_beside_a_rule_that_only_scores() -> (
    None
):
    """The gate passed the answer, so the failed rule in its record decided nothing."""
    cells = _cells(
        status="failed",
        terminal_failure_cause="returned_to_caller",
        attempts=[
            _attempt(
                checks_evaluated=[
                    {**_evaluation("concise", passed=False), "enforcement": "scored"}
                ],
                checks_failed=["concise"],
                fail_category="rubric_failed",
                failure_reasons=[
                    f"MALFORMED: {ANSWER}",
                    "rubric_failed: cites_sources",
                ],
            )
        ],
    )
    assert "failed_checks=concise,cites_sources" in cells


@pytest.mark.parametrize(
    "reason",
    [
        f"rubric_failed: {ANSWER}",
        "rubric_failed: SECRET-ANSWER-TEXT and more",
        "rubric_failed: SECRET-ANSWER-TEXT\n",
        "the reply said rubric_failed: SECRET-ANSWER-TEXT",
        f"rubric_failed: {'SECRET' * 14}",
    ],
)
def test_mirror_names_failed_checks_reads_a_scorer_criterion_from_a_whole_entry_only(
    reason: str,
) -> None:
    cells = _cells(status="failed", quality_gates_failed=[reason])

    assert not any(cell.startswith("failed_checks=") for cell in cells)
    assert "SECRET" not in " | ".join(cells)
