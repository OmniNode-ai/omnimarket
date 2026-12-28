# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28657 -- the two decisions, on cases answered by hand before the code was written."""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.unit

# count tried, serialized size it gave, size with no output, budget -> the next count
NEXT_CASES = [
    (1000, 1500, 500, 1000, 500),  # the output's own share shrinks, not the whole
    (1000, 1001, 1, 1000, 999),
    (1000, 6500, 500, 1000, 83),
    (10, 600, 500, 400, 0),  # the receipt without output is already over
    (10, 600, 500, 500, 0),
    (1, 502, 500, 501, 0),
]


# window, bytes of it before the slice, source size -> output, sent, omitted, representation
U, E = "utf-8", "utf-8+escaped"
EUR = b"\xe2\x82\xac"  # one three-byte character
CUT_CASES = [
    (b"", 0, 0, "", 0, 0, U),
    (b"abcdef", 0, 6, "abcdef", 6, 0, U),
    (b"abcdef", 3, 100, "def", 3, 97, U),
    (b"ab\xc3\xa9", 3, 4, "", 0, 4, U),
    (b"a\xc3\xa9z", 2, 4, "z", 1, 3, U),
    (b"a\xc3\xa9z", 1, 4, "\u00e9z", 3, 1, U),
    (b"xx" + EUR + b"z", 3, 6, "z", 1, 5, U),
    (b"xxx" + EUR + b"z", 3, 7, "\u20acz", 4, 3, U),
    (b"x\xf0\x9f\x98\x80z", 3, 6, "z", 1, 5, U),
    (b"abc\x80def", 3, 7, "\\x80def", 4, 3, E),
    (b"ab\xc3\x80def", 3, 7, "def", 3, 4, U),
    (b"abc\xc3\xa9\x80", 3, 6, "\u00e9\\x80", 3, 3, E),
    (b"\\xff\xff", 0, 5, "\\xff\\xff", 5, 0, E),
    (b"ab\xe2def", 3, 6, "def", 3, 3, U),
    (b"ab\xc3def", 3, 6, "def", 3, 3, U),
    (b"abc\xc3", 3, 4, "\\xc3", 1, 3, E),
]


@pytest.mark.parametrize(("count", "used", "base", "budget", "want"), NEXT_CASES)
def test_the_next_count(
    count: int, used: int, base: int, budget: int, want: int
) -> None:
    from omnimarket.nodes.node_lab_work_unit_effect.handlers import (
        HandlerLabWorkUnitEffect,
    )

    assert HandlerLabWorkUnitEffect.next_count(count, used, base, budget) == want


@pytest.mark.parametrize(
    ("window", "lead", "size", "output", "sent", "omitted", "representation"), CUT_CASES
)
def test_the_cut(
    window: bytes,
    lead: int,
    size: int,
    output: str,
    sent: int,
    omitted: int,
    representation: str,
) -> None:
    from omnimarket.nodes.node_lab_work_unit_effect.handlers import (
        HandlerLabWorkUnitEffect,
    )
    from omnimarket.nodes.node_lab_work_unit_effect.models import (
        ModelLabWorkOutputCutRequest,
    )

    got = HandlerLabWorkUnitEffect.cut(
        ModelLabWorkOutputCutRequest(window=window, lead=lead, source_size=size)
    )
    assert (
        got.output,
        got.sent_source_bytes,
        got.omitted_source_bytes,
        got.representation,
    ) == (output, sent, omitted, representation)
