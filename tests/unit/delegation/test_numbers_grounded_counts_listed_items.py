# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

# Copyright (c) 2026 OmniNode Team
"""A count of items the input lists is a fact of the input (OMN-28120).

RED-first anchor: an answer openai/gpt-4o-mini gave through a customer-style own
key on 2026-12-21. The input lists a development, a stability, a judge and a
collaborator lane; the answer says "four local compose lanes"; the gate refused
it as an ungrounded 4, and a customer with one key has no second model to climb
to, so the request failed. The recorded pair is trimmed to the sentences the
refusal turns on, and those sentences are verbatim.

The rest are controls. The check still refuses every count the input does not
prove, and a request that forbids derived numbers is still obeyed.
"""

from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import pytest

from omnimarket.delegation.content_grounding import (
    evaluate_numeric_grounding,
    resolve_numeric_grounding_policy,
)
from omnimarket.nodes.node_delegation_quality_gate_reducer.handlers.handler_quality_gate import (
    delta,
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

_FIXTURES = Path(__file__).parents[2] / "fixtures" / "delegation" / "omn28120"
_PROMPT = (_FIXTURES / "own_key_listed_lanes_source.txt").read_text()
_ANSWER = (_FIXTURES / "own_key_listed_lanes_response.txt").read_text()

_BULLETS = """Summarize the release. It closes 12 tickets.

Fixed defects:
- crash on startup
- wrong invoice total
- stuck progress bar
"""
_SURVEY = (
    "Summarize the survey. 212 customers answered. The common complaints were "
    "slow loading, confusing settings, and missing translations."
)


def _ungrounded(source: str, answer: str) -> tuple[str, ...]:
    verdict = evaluate_numeric_grounding(
        content=answer,
        grounding_source=source,
        policy=resolve_numeric_grounding_policy(),
    )
    assert verdict.evaluated is True
    return tuple(item.value for item in verdict.ungrounded)


def _gate(prompt: str, answer: str) -> ModelQualityGateResult:
    deterministic, heuristic = resolve_task_class_dod_checks("summarization", prompt)
    return delta(
        ModelQualityGateInput(
            correlation_id=uuid4(),
            task_type="summarization",
            llm_response_content=answer,
            dod_deterministic=deterministic,
            dod_heuristic=heuristic,
        ),
        grounding_source=prompt,
    )


def test_the_recorded_refused_answer_passes_the_number_check() -> None:
    result = _gate(_PROMPT, _ANSWER)

    assert result.passed is True, result.failure_reasons
    assert "numbers_grounded" not in result.skipped_checks
    assert any(
        evaluation.rule == "numbers_grounded" and evaluation.passed
        for evaluation in result.rule_evaluations
    )


def test_the_same_answer_with_a_wrong_count_is_still_refused() -> None:
    result = _gate(_PROMPT, _ANSWER.replace("four local", "five local"))

    assert result.passed is False
    assert "number:5 (five)" in result.ungrounded_identifiers


@pytest.mark.parametrize(
    ("source", "answer"),
    [
        (_BULLETS, "Three defects are fixed."),
        (_BULLETS, "3 defects are fixed."),
        (_SURVEY, "There were three common complaints."),
    ],
)
def test_a_count_equal_to_the_listed_items_is_grounded(
    source: str, answer: str
) -> None:
    assert _ungrounded(source, answer) == ()


# Recorded on 2026-12-21 from the same model and prompt: the answer renames the lanes.
_RENAMED = (
    "The platform operates two execution planes: a local compose lane with four "
    "components (mutable development lane, isolated stability lane, read-only judge "
    "lane, and collaborator lane) and two cloud Kubernetes clusters."
)


def test_a_count_whose_items_the_answer_repeats_is_grounded_under_another_name() -> (
    None
):
    assert _ungrounded(_PROMPT, _RENAMED) == ()


@pytest.mark.parametrize(
    "answer",
    [
        # An item the input's list does not hold.
        _RENAMED.replace("read-only judge", "read-only billing"),
        # A number that is not the length of the list shown.
        _RENAMED.replace("read-only judge lane, ", ""),
        # The right length, with one item shown twice.
        _RENAMED.replace("mutable development lane", "collaborator lane", 1),
    ],
)
def test_a_renamed_count_the_shown_items_do_not_prove_is_refused(answer: str) -> None:
    assert "4" in _ungrounded(_PROMPT, answer)


@pytest.mark.parametrize(
    ("source", "answer", "expected"),
    [
        # One more or one fewer than the list holds.
        (_BULLETS, "Four defects are fixed.", "4"),
        (_SURVEY, "There were 4 common complaints.", "4"),
        # The right length for a list of something else.
        (_PROMPT, "It runs four clusters.", "4"),
        (_PROMPT, "It runs on four hosts.", "4"),
        (_BULLETS, "Three features were added.", "3"),
        # A number that counts nothing.
        (_PROMPT, "It costs 4 percent more.", "4"),
        # A list whose length is open: an item holds its own conjunction.
        (
            "5 notes. The colors are red and white, blue and green.",
            "There are three colors.",
            "3",
        ),
    ],
)
def test_a_count_the_input_does_not_prove_is_refused(
    source: str, answer: str, expected: str
) -> None:
    assert _ungrounded(source, answer) == (expected,)


@pytest.mark.parametrize(
    "restriction",
    [
        "Use only the numbers in the text.",
        "Do not count anything yourself.",
        "Answer without deriving new numbers.",
    ],
)
def test_a_request_that_forbids_derived_numbers_is_obeyed(restriction: str) -> None:
    source = f"{restriction} {_SURVEY}"

    assert _ungrounded(source, "There were three common complaints.") == ("3",)
