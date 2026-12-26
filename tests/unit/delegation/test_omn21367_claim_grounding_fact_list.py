# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A failure written below the line of its pull request supports the claim (OMN-21367).

Two recorded delegation runs, ``bde05cae`` and ``ba20dd36``, ended with no answer
because five drafts in a row were refused for saying "failed" about a pull request
whose brief says so one line further down. Both briefs are cut down here to the
rows the rule reads; repository, numbers and commits are invented.
"""

from __future__ import annotations

import pytest

from omnimarket.delegation.content_grounding import (
    evaluate_claim_grounding,
    resolve_claim_grounding_policy,
)

pytestmark = pytest.mark.unit

_HEAD = "0a1b2c3d4e5f60718293a4b5c6d7e8f901234567"

_RECEIPT_BDE05CAE = f"""\
Write a short final report for a landing worker on sample-repo#4101, head {_HEAD}.
State: ci=RED, red checks: CI Summary, negative-control.
Cause: the package index refused connections for three minutes.
Not done: no commit, push, body edit or rerun.
Result kind: blocked, reason nothing_to_fix.
"""

_RECEIPT_BA20DD36 = f"""\
Write a short factual report of this run. Use only these facts.
PR: example-org/sample-repo#4102, head {_HEAD}, base dev.
State line: ci=RED, red checks: CI Summary, Quality Gate.
Cause from job logs: Quality Gate failed because its result was cancelled.
"""


def _ungrounded(source: str, answer: str) -> list[str]:
    verdict = evaluate_claim_grounding(
        content=answer,
        grounding_source=source,
        policy=resolve_claim_grounding_policy(),
    )
    assert verdict.evaluated is True
    assert verdict.checked_count > 0
    return [claim.group for claim in verdict.ungrounded]


@pytest.mark.parametrize(
    ("source", "answer"),
    [
        (_RECEIPT_BDE05CAE, f"At head {_HEAD}, CI failed on two checks."),
        (_RECEIPT_BDE05CAE, "sample-repo#4101 is blocked, with nothing to fix."),
        (_RECEIPT_BA20DD36, f"At head {_HEAD}, the Quality Gate check failed."),
        (_RECEIPT_BA20DD36, "sample-repo#4102 failed its Quality Gate."),
        (_RECEIPT_BA20DD36, "The CI of #4102 failed."),
    ],
)
def test_claim_grounding_fact_list_state_below_its_pull_request(
    source: str, answer: str
) -> None:
    assert _ungrounded(source, answer) == []


@pytest.mark.parametrize(
    ("source", "answer", "refused"),
    [
        pytest.param(
            "PR sample-repo#1, head 1111aaa.\nCause: 1 failed, 5047 passed.",
            "sample-repo#1 is merged.",
            "completed",
            id="a passed test does not make the pull request merged",
        ),
        pytest.param(
            "PR sample-repo#1, head 1111aaa.\nPR sample-repo#2: ci=RED.",
            "sample-repo#1 failed.",
            "failed",
            id="the state is on the row of another pull request",
        ),
        pytest.param(
            "PR sample-repo#1, head 1111aaa.\nPR sample-repo#2.\nState: ci=RED.",
            "sample-repo#1 failed.",
            "failed",
            id="another pull request starts its own list",
        ),
        pytest.param(
            "PR sample-repo#1, head 1111aaa.\nSee other-repo#1.\nState: ci=RED.",
            "sample-repo#1 failed.",
            "failed",
            id="the same number in another repository is another thing",
        ),
        pytest.param(
            "PR sample-repo#1 follows #2.\nState: ci=RED.",
            "#2 failed.",
            "failed",
            id="a thing the row only mentions gets no rows",
        ),
        pytest.param(
            "PR sample-repo#1.\nFix: commit 2222bbb.\nState: ci=RED.",
            "Commit 2222bbb failed.",
            "failed",
            id="a commit on a later row does not stand for the pull request",
        ),
        pytest.param(
            "PR sample-repo#1, head 1111aaa.\n\nIf a check failed, say so.",
            "sample-repo#1 failed.",
            "failed",
            id="a blank line ends the list",
        ),
        pytest.param(
            "PR sample-repo#1, head 1111aaa.\n=== other report\nState: ci=RED.",
            "sample-repo#1 failed.",
            "failed",
            id="a source with report headers keeps its reports",
        ),
        pytest.param(
            "PR sample-repo#1, head 1111aaa.\nState: ci=GREEN.",
            "sample-repo#1 failed.",
            "failed",
            id="a green list does not support failed",
        ),
    ],
)
def test_claim_grounding_fact_list_still_refuses(
    source: str, answer: str, refused: str
) -> None:
    assert _ungrounded(source, answer) == [refused]
