# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

# Copyright (c) 2026 OmniNode Team
"""A request for N sentences is held to N, for reasoning as well (OMN-28294).

Run c5fcb4b9-fed4-4b6f-ab1d-6c919407ff91 (reasoning) asked to "state in three
sentences which tiers exist and what order a reasoning task climbs them", was
answered with numbered paragraphs and a three-sentence conclusion, and passed.
The fixtures are that run's recorded prompt and answer; lab addresses in the
pasted configuration, private names and model ids are replaced with placeholders.
"""

from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import pytest

from omnimarket.nodes.node_delegation_quality_gate_reducer.handlers.handler_quality_gate import (
    delta,
)
from omnimarket.nodes.node_delegation_quality_gate_reducer.handlers.handler_stated_limit import (
    _sentence_limit,
)
from omnimarket.nodes.node_delegation_quality_gate_reducer.models.model_quality_gate_input import (
    ModelQualityGateInput,
)
from omnimarket.nodes.node_delegation_quality_gate_reducer.models.model_quality_gate_result import (
    ModelQualityGateResult,
)
from omnimarket.nodes.node_delegation_routing_reducer.handlers.handler_delegation_routing import (
    resolve_task_class_dod_checks,
)

pytestmark = pytest.mark.unit

_FIXTURES = Path(__file__).parent / "fixtures" / "omn28294"
_CHECK = "within_sentence_limit"
_REQUEST = "state in three sentences which tiers exist"


def _read(name: str) -> str:
    return (_FIXTURES / name).read_text()


def _gate(content: str, prompt: str) -> ModelQualityGateResult:
    deterministic, heuristic = resolve_task_class_dod_checks("reasoning", prompt)
    return delta(
        ModelQualityGateInput(
            correlation_id=uuid4(),
            task_type="reasoning",
            llm_response_content=content,
            dod_deterministic=deterministic,
            dod_heuristic=heuristic,
        ),
        grounding_source=prompt,
    )


def test_the_recorded_run_no_longer_passes() -> None:
    prompt = _read("c5fcb4b9_prompt.txt")
    assert _REQUEST in prompt

    result = _gate(_read("c5fcb4b9_answer.txt"), prompt)

    assert result.passed is False
    assert any(
        "sentences, the prompt allows at most 3" in reason
        for reason in result.failure_reasons
    ), result.failure_reasons


def test_the_recorded_request_without_a_count_is_judged_as_before() -> None:
    prompt = _read("c5fcb4b9_prompt.txt").replace(_REQUEST, "state which tiers exist")

    _, heuristic = resolve_task_class_dod_checks("reasoning", prompt)
    result = _gate(_read("c5fcb4b9_answer.txt"), prompt)

    assert _CHECK not in heuristic
    assert _CHECK not in {evaluation.rule for evaluation in result.rule_evaluations}
    assert result.passed is True, result.failure_reasons


@pytest.mark.parametrize(
    ("prompt", "limit"),
    [
        (_REQUEST, 3),
        ("Answer in exactly 2 sentences.", 2),
        ("Write exactly five sentences about the ladder.", 5),
        ("In one sentence, what is the order?", 1),
        ("Reply in at most 4 sentences.", 4),
        ("Use at most 4 sentences, not exactly 2 sentences.", 4),
        # a count per item is not a total
        ("Explain each tier in one sentence.", None),
        ("For every tier, answer in exactly two sentences.", None),
        ("Describe the tiers in 2 sentences each.", None),
        ("Describe the tiers in one sentence per tier.", None),
        # a count that is not a request for the answer's length
        ("The log has 3 sentences about the fault.", None),
        ("Look at the first two sentences and explain them.", None),
        ("State which tiers exist.", None),
    ],
)
def test_the_count_is_read_from_the_request(prompt: str, limit: int | None) -> None:
    assert _sentence_limit(prompt) == limit


@pytest.mark.parametrize(
    "request_line",
    [
        "State in three sentences which tiers exist.",
        "State which tiers exist in exactly three sentences.",
    ],
)
def test_reasoning_carries_the_rule_when_a_count_is_asked(request_line: str) -> None:
    _, heuristic = resolve_task_class_dod_checks("reasoning", request_line)
    assert _CHECK in heuristic


def test_an_answer_within_the_count_is_not_refused_for_length() -> None:
    result = _gate(
        "The tiers are local, cheap_cloud and claude. A reasoning task climbs "
        "them in that order. It stops at the first accepted result.",
        _read("c5fcb4b9_prompt.txt"),
    )

    assert not any("sentences" in reason for reason in result.failure_reasons), (
        result.failure_reasons
    )
