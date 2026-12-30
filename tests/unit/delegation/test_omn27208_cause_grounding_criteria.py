# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

# Copyright (c) 2026 OmniNode Team
"""Cause-grounding criteria for the delegation quality gate (OMN-27208).

The check itself landed under OMN-26777; this module pins the acceptance
criteria for it: an invented cause is refused, faithful answers pass, and
the research task class the hook sends a question under binds the check.
"""

from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import pytest

from omnimarket.nodes.node_delegation_quality_gate_reducer.handlers.grounding_checks import (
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
from omnimarket.nodes.node_hook_delegate_effect.models.task_class_by_intent import (
    TASK_CLASS_BY_INTENT,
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


def test_invented_cause_refused() -> None:
    content = _read("yellow_invented_response.txt")
    source = _read("yellow_question_with_material_source.txt")
    deterministic, heuristic = resolve_task_class_dod_checks(_TASK_CLASS, source)
    result = delta(
        ModelQualityGateInput(
            correlation_id=uuid4(),
            task_type=_TASK_CLASS,
            llm_response_content=content,
            dod_deterministic=deterministic,
            dod_heuristic=heuristic,
        ),
        grounding_source=source,
    )

    assert result.passed is False
    row = next(
        (
            evaluation
            for evaluation in result.rule_evaluations
            if evaluation.rule == "causes_grounded"
        ),
        None,
    )
    assert row is not None, result.rule_evaluations
    assert row.passed is False

    control = delta(
        ModelQualityGateInput(
            correlation_id=uuid4(),
            task_type=_TASK_CLASS,
            llm_response_content=content,
            dod_deterministic=deterministic,
            dod_heuristic=[check for check in heuristic if check != "causes_grounded"],
        ),
        grounding_source=source,
    )
    assert control.passed is True, control.failure_reasons


@pytest.mark.parametrize(
    ("response_name", "source_name"),
    [
        ("yellow_unknown_response.txt", "yellow_question_with_material_source.txt"),
        ("yellow_real_cause_response.txt", "yellow_source.txt"),
    ],
)
def test_faithful_answer_passes(response_name: str, source_name: str) -> None:
    result = _gate(_read(response_name), _read(source_name))

    assert result.passed is True, result.failure_reasons
    assert any(
        evaluation.rule == "causes_grounded" and evaluation.passed
        for evaluation in result.rule_evaluations
    ), result.rule_evaluations


def test_contract_binds_cause_check_to_question_answer() -> None:
    task_class = TASK_CLASS_BY_INTENT["research"]
    _, heuristic = resolve_task_class_dod_checks(
        task_class, _read("yellow_question_with_material_source.txt")
    )

    assert resolve_cause_grounding_policy().check_name in heuristic
