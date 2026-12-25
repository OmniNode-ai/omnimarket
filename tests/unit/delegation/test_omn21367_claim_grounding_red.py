# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A red source row grounds a failed claim in the delegation gate (OMN-21367).

The ``failed`` state group had no red wording, so a source row reading
``ci=RED`` never grounded an answer saying the same pull request failed. The
rows below follow the probe recorded on the ticket, with a neutral repository
name.
"""

from __future__ import annotations

import pytest

from omnimarket.delegation.content_grounding import (
    evaluate_claim_grounding,
    resolve_claim_grounding_policy,
)

pytestmark = pytest.mark.unit

_HEAD = "PR sample-repo#1216 head 4be1c9d07a12 run 39892594879"


def _ungrounded(source: str, answer: str) -> list[tuple[str, str | None]]:
    verdict = evaluate_claim_grounding(
        content=answer,
        grounding_source=source,
        policy=resolve_claim_grounding_policy(),
    )
    assert verdict.evaluated is True
    return [(claim.group, claim.anchor) for claim in verdict.ungrounded]


@pytest.mark.parametrize(
    "source_row",
    [
        f"{_HEAD} ci=RED",
        f"{_HEAD} ci=red, review pending",
        f"{_HEAD} Red check: validator-tests (2/4)",
        f"{_HEAD} has 2 red checks",
        f"{_HEAD} state red",
        f"{_HEAD} state=RED",
    ],
)
@pytest.mark.parametrize(
    "answer",
    [
        "sample-repo#1216 failed validator-tests.",
        "sample-repo#1216 has validator-tests failing.",
        "Head 4be1c9d07a12 failed validator-tests.",
        "Run 39892594879 failed.",
    ],
)
def test_claim_grounding_red_is_failed(source_row: str, answer: str) -> None:
    assert _ungrounded(source_row, answer) == []


@pytest.mark.parametrize(
    "source_row",
    [
        f"{_HEAD} ci=GREEN",
        f"{_HEAD} ci=GREEN, state reduced to one reviewer",
        f"{_HEAD} ci=GREEN, covered checks listed",
    ],
)
def test_claim_grounding_green_not_failed(source_row: str) -> None:
    answer = "sample-repo#1216 failed validator-tests."

    # Positive control: the red row grounds this answer, so the refusal is of GREEN.
    assert _ungrounded(f"{_HEAD} ci=RED", answer) == []
    assert _ungrounded(source_row, answer) == [("failed", "sample-repo#1216")]


def test_claim_grounding_red_of_another_row_does_not_ground() -> None:
    source = f"{_HEAD} ci=GREEN\nPR sample-repo#1300 ci=RED"

    assert _ungrounded(source, "sample-repo#1216 failed validator-tests.") == [
        ("failed", "sample-repo#1216")
    ]


@pytest.mark.parametrize(
    "answer",
    [
        "sample-repo#1216 covers the state redesign.",
        "sample-repo#1216 moves state=redacted fields.",
    ],
)
def test_claim_grounding_word_starting_red_is_not_a_failed_claim(answer: str) -> None:
    assert _ungrounded(f"{_HEAD} ci=GREEN", answer) == []


# Cut down from the recorded prompt of run 2e88ae49 to the one row the rule reads
# for the run id. The repository, pull request, head and run are invented.
_RECEIPT_2E88AE49_ROW = (
    "- PR sample-repo#4101 head 0a1b2c3d4e5f60718293a4b5c6d7e8f901234567, base main, "
    "ci=RED: validate-plugin and validator-tests (2/4), run 55500011122."
)


def test_claim_grounding_receipt_2e88ae49_red_row_grounds_failing_clause() -> None:
    # The clause after the comma is the one the recorded gate message quoted; it
    # named no identifier, so it takes the run id of the clause before it.
    answer = (
        "Run 55500011122 is red, "
        "with validate-plugin and validator-tests (2/4) failing."
    )

    assert _ungrounded(_RECEIPT_2E88AE49_ROW, answer) == []
