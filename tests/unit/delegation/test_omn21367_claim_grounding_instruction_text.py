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
