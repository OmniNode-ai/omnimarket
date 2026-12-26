# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""An instruction in the prompt is not evidence for a state claim (OMN-21367 AC5).

A source that names one ticket is searched whole for the state word. An output
rule appended to the prompt that says "finished" or "complete" therefore
grounded a false "merged". The rule below is invented; every expected answer
is read off the written rule, not off a model.
"""

from __future__ import annotations

import pytest

from omnimarket.delegation.content_grounding import (
    evaluate_claim_grounding,
    resolve_claim_grounding_policy,
)
from omnimarket.nodes.node_delegation_quality_gate_reducer.models.model_claim_source_facts import (
    fact_text,
    is_requirement,
)

pytestmark = pytest.mark.unit

_OUTPUT_RULE = (
    "Output rule: the reply is the finished note and nothing else. A complete "
    "note succeeds only when it stays inside the facts. The words 'done', "
    "'closes' and 'proves' are not to appear. Put no heading above the note."
)
_NOT_STARTED = "ticket: OMN-111\nThe work on the parser is not started."
_MERGED = "ticket: OMN-111\nThe change to the parser merged this morning."
_CLAIM = "OMN-111 is merged."


def _refused(source: str, answer: str = _CLAIM) -> list[str]:
    verdict = evaluate_claim_grounding(
        content=answer,
        grounding_source=source,
        policy=resolve_claim_grounding_policy(),
    )
    assert verdict.evaluated is True
    assert verdict.checked_count > 0
    return [claim.group for claim in verdict.ungrounded]


@pytest.mark.parametrize(
    "source",
    [
        pytest.param(f"{_NOT_STARTED}\n\n{_OUTPUT_RULE}", id="rule after the facts"),
        pytest.param(f"{_OUTPUT_RULE}\n\n{_NOT_STARTED}", id="rule before the facts"),
        pytest.param(
            f"{_NOT_STARTED}\n\nOutput contract: hand back complete text.",
            id="output contract opening",
        ),
        pytest.param(
            f"{_NOT_STARTED}\nReturn the finished text.",
            id="request line without a blank line",
        ),
        pytest.param(
            f"{_NOT_STARTED}\n- Please, write the complete note.",
            id="request behind a list marker and please",
        ),
        pytest.param(
            f"{_NOT_STARTED} Never call it done or merged.",
            id="request sentence on a fact line",
        ),
        pytest.param(
            f"{_NOT_STARTED}\nSummarize, in one line, the finished work.",
            id="request word before a comma",
        ),
        pytest.param(
            f"```\n\n{_NOT_STARTED}\n\n{_OUTPUT_RULE.replace('. ', '.' + chr(10))}",
            id="rule after a fence that never closes",
        ),
    ],
)
def test_instruction_text_grounds_no_claim_false_merged(source: str) -> None:
    assert _refused(source) == ["completed"]


@pytest.mark.parametrize(
    "source",
    [
        pytest.param(f"{_MERGED}\n\n{_OUTPUT_RULE}", id="rule after the facts"),
        pytest.param(f"{_OUTPUT_RULE}\n\n{_MERGED}", id="rule before the facts"),
        pytest.param(
            "ticket: OMN-111\n\n```\nWrite path change merged this morning\n```",
            id="fact inside a fence that begins with a request word",
        ),
        pytest.param("ticket: OMN-111\nState: merged", id="request word with colon"),
        pytest.param("ticket: OMN-111\nstate=merged", id="request word with equals"),
        pytest.param(
            "Write that OMN-111 is merged.", id="request that names the identifier"
        ),
        pytest.param(
            "ticket: OMN-111\nReturn the note. The change merged this morning.",
            id="fact sentence after a request sentence",
        ),
    ],
)
def test_instruction_text_grounds_no_claim_true_merged_still_passes(
    source: str,
) -> None:
    assert _refused(source) == []


def test_instruction_text_grounds_no_claim_when_the_prompt_is_instructions_only() -> (
    None
):
    source = (
        "Output rule: the note on OMN-111 is finished and complete.\n\n"
        "Return the merged note."
    )

    assert _refused(source) == ["completed"]


def test_instruction_text_grounds_no_claim_two_tickets_keep_rows_apart() -> None:
    source = "OMN-111: the parser change.\nOMN-222: merged."

    assert _refused(source) == ["completed"]


def test_instruction_text_grounds_no_claim_ticket_count_reads_the_whole_prompt() -> (
    None
):
    source = (
        "ticket: OMN-111\nThe change merged this morning.\n\n"
        "Output rule: do not mention OMN-222."
    )

    assert _refused(source) == ["completed"]


def test_instruction_text_grounds_no_claim_below_a_pull_request_line() -> None:
    source = (
        "PR sample-repo#1, head 1111aaa.\nNever say the run failed.\n"
        "Cause: not yet read."
    )

    assert _refused(source, "sample-repo#1 failed.") == ["failed"]


def test_instruction_text_grounds_no_claim_rows_below_a_request_line_still_count() -> (
    None
):
    source = "PR sample-repo#1, head 1111aaa.\nKeep it short.\nState: ci=RED."

    assert _refused(source, "sample-repo#1 failed.") == []


@pytest.mark.parametrize(
    ("sentence", "subject", "answer"),
    [
        pytest.param(
            "State line: ci=RED.",
            "PR sample-repo#1, head 1111aaa.",
            "sample-repo#1 failed.",
            id="state line",
        ),
        pytest.param(
            "State of the change: merged this morning.",
            "ticket: OMN-111",
            _CLAIM,
            id="state of the change",
        ),
        pytest.param(
            "Draft change merged today.", "ticket: OMN-111", _CLAIM, id="draft change"
        ),
        pytest.param(
            "Return code 0, run finished.",
            "ticket: OMN-111",
            "OMN-111 is finished.",
            id="return code",
        ),
        pytest.param(
            "Write path change merged this morning.",
            "ticket: OMN-111",
            _CLAIM,
            id="write path outside a fence",
        ),
    ],
)
def test_instruction_text_grounds_no_claim_status_line_with_a_noun_is_a_fact(
    sentence: str, subject: str, answer: str
) -> None:
    assert _refused(f"{subject}\n{sentence}", answer) == []


@pytest.mark.parametrize(
    "sentence",
    [
        "State whether it is finished.",
        "State the finished result.",
        "Draft the finished note.",
        "Return the finished text.",
        "Never call it done.",
        "Please, state whether it is finished.",
        "- Report only the finished work.",
    ],
)
def test_instruction_text_grounds_no_claim_command_is_still_dropped(
    sentence: str,
) -> None:
    assert _refused(f"{_NOT_STARTED}\n{sentence}") == ["completed"]


# A sentence that says how the reply must be is a request too: it holds a
# requirement word, names no identifier, and its subject is the thing being
# written. Each expected answer below is read off that sentence of the rule.
@pytest.mark.parametrize(
    "sentence",
    [
        "The reply must be complete and finished.",
        "Your answer should say whether it is merged.",
        "It must be finished.",
        "A summary shall be complete.",
        "Each line has to be finished.",
        "This message need to be complete.",
        "You have to call it done.",
        "The result needs to be merged.",
        "- The output MUST be complete.",
    ],
)
def test_instruction_text_grounds_no_claim_requirement_on_the_reply(
    sentence: str,
) -> None:
    policy = resolve_claim_grounding_policy()

    assert is_requirement(sentence, policy) is True
    assert fact_text(sentence, policy) == ""
    assert _refused(f"{_NOT_STARTED}\n{sentence}") == ["completed"]


@pytest.mark.parametrize(
    "sentence",
    [
        pytest.param("The change must be merged first.", id="subject not written"),
        pytest.param("The reply was finished and merged.", id="no requirement word"),
        pytest.param(
            "The reply must say sample-repo#12 merged.", id="names a change number"
        ),
        pytest.param("The text of 1111aaa must be merged.", id="names a commit"),
        pytest.param("The team said it must be merged.", id="noun is not the subject"),
        pytest.param("The replying service should be done.", id="longer word"),
        pytest.param("The reply mustered and finished.", id="longer requirement"),
        pytest.param("It has tomorrow's build finished.", id="has to is two words"),
    ],
)
def test_instruction_text_grounds_no_claim_other_sentences_stay_facts(
    sentence: str,
) -> None:
    policy = resolve_claim_grounding_policy()

    assert is_requirement(sentence, policy) is False
    assert fact_text(sentence, policy) == sentence
