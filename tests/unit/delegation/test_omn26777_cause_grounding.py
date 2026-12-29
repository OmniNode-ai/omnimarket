# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

# Copyright (c) 2026 OmniNode Team
"""Cause grounding in the delegation quality gate (OMN-26777).

RED-first anchor: on 2026-11-29 a delegated question, "why yellow answer text",
was answered by Qwen3.8-27B with a guess (a theme setting or code highlighting).
The input held no cause at all, the answer cites no identifier, and the gate
passed it, so it was shown as fact. The real cause is that the hook returns a
delegated answer as a blocked-prompt warning.

The run's own prompt and answer are not on the lab host; the fixtures are
rebuilt from the ticket's description of that run. The question class the hook
sends is ``research`` (``TASK_CLASS_BY_INTENT["research"]``).

OMN-19432: the rule now applies only where the request hands over material, so
the refusal cases ask the question with some attached. Asked bare, it is not
judged (``test_the_bare_question_is_not_judged``).
"""

from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import pytest

from omnimarket.nodes.node_delegation_quality_gate_reducer.handlers.grounding_checks import (
    evaluate_cause_grounding,
    resolve_cause_grounding_policy,
)
from omnimarket.nodes.node_delegation_quality_gate_reducer.handlers.handler_quality_gate import (
    delta,
)
from omnimarket.nodes.node_delegation_quality_gate_reducer.models.model_quality_gate_input import (
    ModelQualityGateInput,
)
from omnimarket.nodes.node_delegation_routing_reducer.handlers.handler_delegation_routing import (
    resolve_task_class_dod_checks,
)

pytestmark = pytest.mark.unit

_FIXTURES = Path(__file__).parents[2] / "fixtures" / "delegation" / "omn26777"
_TASK_CLASS = "research"


def _read(name: str) -> str:
    return (_FIXTURES / name).read_text()


def _gate(content: str, source: str):
    deterministic, heuristic = resolve_task_class_dod_checks(_TASK_CLASS, source)
    return delta(
        ModelQualityGateInput(
            correlation_id=uuid4(),
            task_type=_TASK_CLASS,
            llm_response_content=content,
            dod_deterministic=deterministic,
            dod_heuristic=heuristic,
        ),
        grounding_source=source,
    )


def test_recorded_question_and_invented_cause_do_not_pass() -> None:
    result = _gate(
        _read("yellow_invented_response.txt"),
        _read("yellow_question_with_material_source.txt"),
    )

    assert result.passed is False
    assert any(
        reason.startswith("UNGROUNDED:") and "cause" in reason
        for reason in result.failure_reasons
    ), result.failure_reasons
    assert any(row.startswith("cause:") for row in result.ungrounded_identifiers), (
        result.ungrounded_identifiers
    )


def test_an_answer_that_says_the_cause_is_unknown_passes() -> None:
    result = _gate(
        _read("yellow_unknown_response.txt"),
        _read("yellow_question_with_material_source.txt"),
    )

    assert result.passed is True, result.failure_reasons
    assert any(
        evaluation.rule == "causes_grounded" and evaluation.passed
        for evaluation in result.rule_evaluations
    )


def test_an_answer_that_names_the_cause_the_input_holds_passes() -> None:
    result = _gate(_read("yellow_real_cause_response.txt"), _read("yellow_source.txt"))

    assert result.passed is True, result.failure_reasons
    assert any(
        evaluation.rule == "causes_grounded" and evaluation.passed
        for evaluation in result.rule_evaluations
    )


def test_the_invented_cause_is_also_refused_beside_a_source_with_the_real_one() -> None:
    result = _gate(_read("yellow_invented_response.txt"), _read("yellow_source.txt"))

    assert result.passed is False


def test_without_a_source_the_check_is_skipped_and_recorded_never_passed() -> None:
    deterministic, heuristic = resolve_task_class_dod_checks(_TASK_CLASS, None)
    result = delta(
        ModelQualityGateInput(
            correlation_id=uuid4(),
            task_type=_TASK_CLASS,
            llm_response_content=_read("yellow_invented_response.txt"),
            dod_deterministic=deterministic,
            dod_heuristic=heuristic,
        )
    )

    assert "causes_grounded" in result.skipped_checks


def test_the_bare_question_is_not_judged() -> None:
    result = _gate(
        _read("yellow_invented_response.txt"), _read("yellow_question_only_source.txt")
    )

    assert all(row.rule != "causes_grounded" for row in result.rule_evaluations)


def test_the_research_class_binds_the_check_in_its_contract() -> None:
    _, heuristic = resolve_task_class_dod_checks(
        _TASK_CLASS, _read("yellow_question_with_material_source.txt")
    )

    assert resolve_cause_grounding_policy().check_name in heuristic


@pytest.mark.parametrize(
    "answer",
    [
        "The build failed because the lockfile is stale.",
        "It is probably a theme setting.",
        "This is due to code highlighting.",
    ],
)
def test_a_cause_with_no_support_in_the_source_is_reported(answer: str) -> None:
    verdict = evaluate_cause_grounding(
        content=answer,
        grounding_source="Why did it happen?",
        policy=resolve_cause_grounding_policy(),
    )

    assert verdict.evaluated is True
    assert len(verdict.ungrounded) == 1


@pytest.mark.parametrize(
    "answer",
    [
        "The build failed because the lockfile is stale.",
        "The cause is unknown from the input.",
        "No code here; it is probably a theme setting (unverified).",
        "Version 2 is the newest, so use it.",
    ],
)
def test_supported_hedged_or_causeless_answers_are_not_refused(answer: str) -> None:
    verdict = evaluate_cause_grounding(
        content=answer,
        grounding_source="Why did the build fail? The lockfile is stale and was not regenerated.",
        policy=resolve_cause_grounding_policy(),
    )

    assert verdict.evaluated is True
    assert verdict.ungrounded == ()


def test_an_input_that_does_not_ask_for_a_cause_is_not_evaluated() -> None:
    verdict = evaluate_cause_grounding(
        content="Early validation lowers risk because rejected requests never reach the handlers.",
        grounding_source="Explain the runtime ingress boundary.",
        policy=resolve_cause_grounding_policy(),
    )

    assert verdict.evaluated is False
