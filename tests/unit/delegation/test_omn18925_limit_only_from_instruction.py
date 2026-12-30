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

# 140 words in 20 sentences: over every limit the prompts below name.
_LONG = " ".join(["The harbor crew repainted the north pier."] * 20)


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


# Each shape a second reader found losing its limit, beside the case that reads
# much the same and must not set one.
_FACTS = "Summarize the reading.\nFacts:\n- the crew painted\n- the reader left\n"


@pytest.mark.parametrize(
    ("asked", "material"),
    [
        pytest.param(
            _FACTS + "In at most 80 words, summarize the facts.",
            _FACTS + "- the memo was held to at most 80 words",
            id="count before the verb",
        ),
        pytest.param(
            _FACTS + "One paragraph, at most 80 words.",
            _FACTS + "- one paragraph of at most 80 words was filed",
            id="bare format",
        ),
        pytest.param(
            _FACTS + "Word limit: at most 80 words.",
            "Summarize the reading. Facts: the word limit was at most 80 words.",
            id="named limit",
        ),
        pytest.param(
            _FACTS + "Next, write a title of at most 8 words.",
            "Summarize the reading.\nFacts:\nThe clerk wrote a title of at most 8 words.",
            id="ask after next",
        ),
        pytest.param(
            _FACTS + "Requirements:\n- a summary of no more than 50 words",
            _FACTS + "- a summary of no more than 50 words",
            id="listed requirement",
        ),
        pytest.param(
            _FACTS + "\nRules:\n- one paragraph of at most 80 words",
            "Summarize the reading.\n## Notes\n\n- one paragraph of at most 80 words",
            id="listed rule",
        ),
        pytest.param(
            "Notes:\n- the crew painted\n"
            "Turn these into a summary of at most 40 words.",
            "Summarize the reading.\nNotes:\n"
            "The crew turned these into a summary of at most 40 words.",
            id="turn these into",
        ),
        pytest.param(
            _FACTS + "Read every fact below and summarize them in at most 3 sentences.",
            "Summarize the reading. Facts: the reader read every fact and summarized "
            "them in at most 3 sentences.",
            id="every fact then a total",
        ),
        pytest.param(
            "Summarize the report for every reader in at most 3 sentences.",
            "Summarize the reports. For each report, at most 3 sentences.",
            id="for every reader",
        ),
        pytest.param(
            'The panel is 5" wide. Reply in at most 30 words about the "screen".',
            'The note says "reply in at most 30 words". Summarize it.',
            id="inch mark before a quoted word",
        ),
        pytest.param(
            _FACTS + "In at most 50 words, say what was painted.",
            _FACTS + "- they said it in at most 50 words",
            id="past tense after the ask",
        ),
        pytest.param(
            _FACTS + "In at most 5 words, what did they do?",
            _FACTS + "- in at most 5 words, they told the crew",
            id="question",
        ),
        pytest.param(
            _FACTS + "\n- At most 5 words.",
            _FACTS + "\n- at most 5 words were used",
            id="bare count as a list item",
        ),
        pytest.param(
            "Report the pier.\n- a summary in one sentence",
            "Report the pier.\n- the ground in one sentence",
            id="one sentence for the answer or for one item",
        ),
        pytest.param(
            "Summarize every fact below in at most 3 sentences.",
            "Summarize the log and explain each error in one sentence.",
            id="one total or one each",
        ),
        pytest.param(
            "Summarize every report in at most 3 sentences.",
            "Explain every tier in one sentence.",
            id="every one under a ceiling",
        ),
        pytest.param(
            "Compare each option, in at most 3 sentences.",
            "Compare each option in at most 3 sentences.",
            id="count set apart from each",
        ),
        pytest.param(
            _FACTS + "The text we sent needs to be at most 40 words.",
            _FACTS + "The text we sent was at most 40 words.",
            id="requirement with a past tense",
        ),
        pytest.param(
            _FACTS + "For people who were not there at most 40 words.",
            _FACTS + "They were told in at most 40 words.",
            id="past tense in a side clause",
        ),
        pytest.param(
            _FACTS + "What we got wrong in at most 40 words.",
            _FACTS + "He got it wrong in at most 40 words.",
            id="question word",
        ),
        pytest.param(
            _FACTS + "- At most 80 words, please.",
            _FACTS + "- at most 80 words, the clerk",
            id="polite list item",
        ),
    ],
)
def test_an_asked_limit_is_kept_beside_the_material_one(
    asked: str, material: str
) -> None:
    assert _limit_refusals(asked) != ()
    assert _limit_refusals(material) == ()


# One case for each condition that keeps a limit where the material rules would
# otherwise drop it.
@pytest.mark.parametrize(
    "prompt",
    [
        pytest.param(
            'A 5"-wide label. Reply in at most 30 words for the 7" one.',
            id="inch marks on words",
        ),
        pytest.param(_FACTS + "- summarize them in at most 5 words", id="verb first"),
        pytest.param(
            _FACTS + "- in at most 5 words, summarize them", id="verb after a comma"
        ),
        pytest.param(
            _FACTS + "- read them and write at most 5 words", id="verb after and"
        ),
        pytest.param(
            _FACTS + "- in your answer at most 5 words", id="names your answer"
        ),
        pytest.param(_FACTS + "- what broke at most 5 words", id="opens on what"),
        pytest.param(_FACTS + "- we need at most 5 words", id="we need in a list"),
        pytest.param(_FACTS + "- the cause at most 5 words?", id="asks a question"),
        pytest.param(
            "Facts: the crew painted.\n- a summary of no more than 50 words",
            id="list after a header that holds its own prose",
        ),
        pytest.param(
            _FACTS + "The changes it made, at most 40 words.",
            id="clause break after the past tense",
        ),
        pytest.param("The ground in one sentence.", id="no header, not listed"),
        pytest.param(
            "Report the pier.\n- the ground in at most one sentence",
            id="no header, a ceiling",
        ),
        pytest.param(
            "Report the pier.\n- a verdict in one sentence", id="no header, a new thing"
        ),
        pytest.param(
            "Report the pier.\n- the summary in one sentence",
            id="no header, names the answer",
        ),
        pytest.param(
            "Read each fact then summarize them in at most 3 sentences.",
            id="each in an earlier asking clause",
        ),
        pytest.param(
            "Summarize the report for each reader in at most 3 sentences.",
            id="for each reader",
        ),
        pytest.param(
            "Summarize the report for every reader in 3 sentences.",
            id="for every reader, bare count",
        ),
        pytest.param(
            "Summarize every fact below in 3 sentences.",
            id="every fact below, bare count",
        ),
    ],
)
def test_an_ask_keeps_its_limit(prompt: str) -> None:
    assert _limit_refusals(prompt) != ()


def test_a_count_followed_by_a_past_tense_sets_no_limit() -> None:
    assert _limit_refusals("Facts:\nAt most 5 words were used.") == ()
