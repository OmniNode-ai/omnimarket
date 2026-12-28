# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A limit a request sets on one part of the answer does not hold the whole answer (OMN-28294).

Run e8069e0e (summarization) asked for an answer in two parts and limited the
second one to 90 words. All four answers, of 387 to 417 words, were refused as
over 90. The requests here have that shape; every text is invented.
"""

from __future__ import annotations

from uuid import uuid4

import pytest

from omnimarket.nodes.node_delegation_quality_gate_reducer.handlers.handler_quality_gate import (
    delta,
)
from omnimarket.nodes.node_delegation_quality_gate_reducer.models.model_quality_gate_input import (
    ModelQualityGateInput,
)

pytestmark = pytest.mark.unit

_TWO_PARTS = (
    "Report on the harbour survey. Reply with exactly two parts.\n"
    "Part 1: a table with one row per pier.\n"
    "Part 2: one plain paragraph of {limit}, no headings and no lists.\n"
)


def _failures(prompt: str, answer: str, check: str) -> tuple[str, ...]:
    """The reasons that name the request's limit; a lone length check decides nothing else."""
    result = delta(
        ModelQualityGateInput(
            correlation_id=uuid4(),
            task_type="summarization",
            llm_response_content=answer,
            dod_deterministic=(),
            dod_heuristic=(check,),
        ),
        grounding_source=prompt,
    )
    return tuple(r for r in result.failure_reasons if "the prompt allows" in r)


def _words(count: int) -> str:
    return " ".join(["pier"] * (count - 1)) + " stands."


def _sentences(count: int) -> str:
    return " ".join(["The pier stands."] * count)


@pytest.mark.parametrize(
    "prompt",
    [
        pytest.param(_TWO_PARTS.format(limit="at most 90 words"), id="part 2"),
        pytest.param("Section B. No more than 90 words on the piers.", id="section b"),
        pytest.param("(part two) at most 90 words", id="part two"),
    ],
)
def test_a_word_limit_of_one_part_does_not_hold_the_whole_answer(prompt: str) -> None:
    assert _failures(prompt, _words(400), "within_word_limit") == ()


@pytest.mark.parametrize("limit", ["at most three sentences", "exactly 3 sentences"])
def test_a_sentence_limit_of_one_part_does_not_hold_the_whole_answer(
    limit: str,
) -> None:
    prompt = _TWO_PARTS.format(limit=limit)
    assert _failures(prompt, _sentences(9), "within_sentence_limit") == ()


@pytest.mark.parametrize(
    ("prompt", "limit"),
    [
        pytest.param("Summarize the survey in at most 90 words.", 90, id="plain"),
        pytest.param("Rules:\n1. At most 90 words.\n2. No lists.", 90, id="a rule"),
        pytest.param("Task: a reply of at most 90 words.", 90, id="a label"),
        pytest.param(
            "Say which part of the pier fails, in at most 90 words.", 90, id="the word"
        ),
        pytest.param(
            _TWO_PARTS.format(limit="at most 90 words")
            + "The whole reply has at most 200 words.",
            200,
            id="a part and the whole",
        ),
    ],
)
def test_a_limit_of_the_whole_answer_still_refuses_a_longer_one(
    prompt: str, limit: int
) -> None:
    assert _failures(prompt, _words(limit), "within_word_limit") == ()
    (reason,) = _failures(prompt, _words(limit + 1), "within_word_limit")
    assert f"at most {limit}" in reason


def test_a_sentence_limit_of_the_whole_answer_still_refuses_a_longer_one() -> None:
    prompt = "Summarize the survey in at most three sentences."
    assert _failures(prompt, _sentences(3), "within_sentence_limit") == ()
    assert _failures(prompt, _sentences(4), "within_sentence_limit") != ()
