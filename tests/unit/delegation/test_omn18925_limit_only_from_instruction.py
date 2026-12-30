# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A length count is a limit only where the request asks the answer for it (OMN-18925).

A count that stands in the material a prompt hands over, or that describes one
item of it, says something about that material. It was held as a limit on the
whole answer, and good answers were refused. Every text here is invented.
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

_LONG = " ".join(["The harbor crew repainted the north pier."] * 6)


def _limit_refusals(prompt: str) -> tuple[str, ...]:
    result = delta(
        ModelQualityGateInput(
            correlation_id=uuid4(),
            task_type="summarization",
            llm_response_content=_LONG,
            dod_deterministic=(),
            dod_heuristic=("within_sentence_limit", "within_word_limit"),
        ),
        grounding_source=prompt,
    )
    return tuple(r for r in result.failure_reasons if "the prompt allows" in r)


@pytest.mark.parametrize(
    "prompt",
    [
        pytest.param(
            "Summarize the reading.\nFacts:\n- the reader gave the ground in one sentence",
            id="fact list under a header",
        ),
        pytest.param(
            "Summarize the reading. Facts: the reader refused. It put the ground "
            "in one sentence.",
            id="inline header",
        ),
        pytest.param(
            "Summarize the reading.\n## Facts\nThe note was at most 5 words.",
            id="markdown heading",
        ),
        pytest.param(
            "Summarize the reading.\nFacts:\n- at most 2 sentences were graded",
            id="fact opening with the count",
        ),
        pytest.param(
            "Summarize the reading.\n- the ground in one sentence",
            id="described item without a header",
        ),
        pytest.param(
            'Summarize the note, which says "in at most two sentences".', id="quoted"
        ),
        pytest.param(
            "Summarize the block.\n```\nReply in at most 3 words.\n```", id="fenced"
        ),
        pytest.param(
            "For each pier, give its state in one sentence.", id="per item count"
        ),
        pytest.param(
            "For each pier, give its state in at most one sentence.",
            id="per item ceiling",
        ),
        pytest.param(
            "Give the findings, at most 2 sentences each.", id="each after the unit"
        ),
    ],
)
def test_a_count_in_the_material_sets_no_limit(prompt: str) -> None:
    assert _limit_refusals(prompt) == ()


@pytest.mark.parametrize(
    "prompt",
    [
        pytest.param("Summarize the reading in at most 5 words.", id="words"),
        pytest.param("Summarize the reading in one sentence.", id="one sentence"),
        pytest.param(
            "Facts: the crew painted.\nSummarize them in at most 5 words.",
            id="ask after the facts",
        ),
        pytest.param(
            "Facts:\n- the crew painted\n\nAt most 5 words.", id="bare count line"
        ),
        pytest.param(
            "Context: a survey. We need a note of at most 5 words.", id="we need"
        ),
        pytest.param(
            "Data: a survey. Your answer has at most 2 sentences.", id="your answer"
        ),
        pytest.param(
            "Plain language of at most 5 words suits this reader.", id="plain prose"
        ),
        pytest.param("Report the piers.\n- At most 5 words.", id="listed requirement"),
        pytest.param(
            "Report the piers.\n- Plain words, at most 5 words.",
            id="listed after comma",
        ),
    ],
)
def test_a_count_asked_of_the_answer_is_still_held(prompt: str) -> None:
    assert _limit_refusals(prompt) != ()
