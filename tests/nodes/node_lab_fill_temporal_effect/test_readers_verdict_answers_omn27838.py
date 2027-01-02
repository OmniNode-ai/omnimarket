# SPDX-FileCopyrightText: 2027 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""An ending with a verdict is a reader's, and only its verdict words answer a head (OMN-27838)."""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.handler_second_reader_asked import (
    _readers_answers,
)

WORDS = ("accept", "accepted", "refuse", "refused")
A, B, C = "a" * 40, "b" * 40, "c" * 12


@pytest.mark.parametrize(
    ("pr", "head", "verdict", "answered"),
    [
        ("omnimarket#1", A, "", None),
        ("omnimarket#1", A, "  ", None),
        ("", "", "accepted", ()),
        ("omnimarket#1", A, "accepted", (("omnimarket#1", A),)),
        ("OmniNode-ai/omnimarket#1", A, "REFUSED", (("omnimarket#1", A),)),
        ("omnimarket#1", A, "incomplete", ()),
        ("omnimarket#1", A, "not-accepted", ()),
        ("omnimarket#1", "", "accepted", ()),
        ("omnimarket#1", "none", "accepted", ()),
        ("omnimarket#1,omnidash#2", A, "accepted", ()),
        (
            "omnimarket#1, omnidash#2",
            f"{A}, {C}",
            "accepted",
            (("omnimarket#1", A), ("omnidash#2", C)),
        ),
        (
            "omnimarket#9826,omnimarket#9865,omnimarket#9504",
            f"{A},{B},{C}",
            "9865:accepted,9826:refused",
            (("omnimarket#9826", A), ("omnimarket#9865", B)),
        ),
        (
            "omnimarket#1,omnimarket#2",
            f"{A},{B}",
            "omnimarket#1:accepted, 2:incomplete",
            (("omnimarket#1", A),),
        ),
        ("omnimarket#1", A, "1:accepted,1:refused", ()),
        ("omnimarket#1", A, "1:accepted,1:incomplete", ()),
        ("omnimarket#1", A, "1:accepted,1:Accepted", (("omnimarket#1", A),)),
        ("omnimarket#1", A, "accepted,2:refused", ()),
        ("omnimarket#1,omnimarket#1", f"{A},{B}", "accepted", ()),
        ("omnimarket#1", A, "1:accept,1:accepted", ()),
        (
            "omnimarket#7,omnidash#7",
            f"{A},{B}",
            "7:refused",
            (("omnimarket#7", A), ("omnidash#7", B)),
        ),
    ],
)
def test_ready_ending_asks_for_reader_answers_of_a_verdict(
    pr: str, head: str, verdict: str, answered: tuple[tuple[str, str], ...] | None
) -> None:
    assert _readers_answers(pr, head, verdict, WORDS) == answered
