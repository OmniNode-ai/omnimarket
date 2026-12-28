# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The two decisions of the first naming rule, each asked alone (OMN-28682).

The expected answers are written here from the rule's words: every pattern of the facts of one job, and the
namings of two and three jobs in every order.
"""

from __future__ import annotations

import itertools
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from omnimarket.models.model_first_naming import ModelNaming, ModelNamingFacts
from omnimarket.nodes.node_first_naming_owner_compute.handlers.handler_first_naming_owner_compute import (
    first_owner,
    namings,
)

pytestmark = pytest.mark.unit

T = datetime(2026, 12, 25, 10, 0, 0, tzinfo=UTC)


def at(seconds: int) -> datetime:
    return T + timedelta(seconds=seconds)


# (claim names it, hand-off time, end names it, end time) to the instant that counts; the claim is at 0 seconds
PRESENCE = [
    (False, None, False, None, None),
    (False, None, False, 30, None),
    (False, None, True, None, None),
    (False, None, True, 30, 30),
    (False, 20, False, None, 20),
    (False, 20, False, 10, 20),
    (False, 20, True, None, 20),
    (False, 20, True, 30, 20),
    (True, None, False, None, 0),
    (True, None, False, 30, 0),
    (True, None, True, None, 0),
    (True, None, True, 30, 0),
    (True, 20, False, None, 0),
    (True, 20, False, 30, 0),
    (True, 20, True, None, 0),
    (True, 20, True, 30, 0),
]


@pytest.mark.parametrize(("claim", "handed", "end", "ended", "counts"), PRESENCE)
def test_first_naming_owner_of_one_job_for_every_presence_pattern(
    claim: bool, handed: int | None, end: bool, ended: int | None, counts: int | None
) -> None:
    fact = ModelNamingFacts(
        version="2",
        claim_names_it=claim,
        claimed_at=at(0),
        handed_at=None if handed is None else at(handed),
        end_names_it=end,
        ended_at=None if ended is None else at(ended),
    )
    expected = () if counts is None else (ModelNaming(version="2", instant=at(counts)),)
    assert namings((fact,)) == expected


def test_first_naming_owner_takes_the_earliest_of_hand_off_and_end() -> None:
    fact = ModelNamingFacts(
        version="2",
        claim_names_it=False,
        claimed_at=at(0),
        handed_at=at(40),
        end_names_it=True,
        ended_at=at(30),
    )
    assert namings((fact,)) == (ModelNaming(version="2", instant=at(30)),)


@pytest.mark.parametrize(
    ("rows", "expected"),
    [
        ([], None),
        ([("2", 5)], "2"),
        ([("2", 5), ("1.1", 9)], "2"),
        ([("2", 9), ("1.1", 5)], "1.1"),
        ([("2", 5), ("1.1", 5)], None),
        ([("2", 5), ("2", 5)], "2"),
        ([("2", 5), ("1.1", 5), ("2", 9)], None),
        ([("2", 5), ("1.1", 5), ("control", 1)], "control"),
        ([("2", 5), ("2", 5), ("1.1", 9)], "2"),
        ([("2", 5), ("2", 5), ("1.1", 5)], None),
        ([("2", 1), ("1.1", 5), ("control", 5)], "2"),
    ],
)
def test_first_naming_owner_over_every_order(
    rows: list[tuple[str, int]], expected: str | None
) -> None:
    given = [ModelNaming(version=version, instant=at(s)) for version, s in rows]
    for order in itertools.permutations(given):
        assert first_owner(tuple(order)) == expected, order


def test_first_naming_owner_refuses_an_instant_without_a_zone() -> None:
    with pytest.raises(ValidationError):
        ModelNaming(version="2", instant=datetime(2026, 12, 25, 10, 0, 0))
    with pytest.raises(ValidationError):
        ModelNamingFacts(
            version="2",
            claim_names_it=True,
            claimed_at=datetime(2026, 12, 25, 10, 0, 0),
            handed_at=None,
            end_names_it=False,
            ended_at=None,
        )
