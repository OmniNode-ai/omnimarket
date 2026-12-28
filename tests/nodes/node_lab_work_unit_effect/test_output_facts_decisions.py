# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28657 -- the two decisions, on cases answered by hand before the code was written."""

from __future__ import annotations

from typing import Any

import pytest

pytestmark = pytest.mark.unit

_DECLARED = 1000
# requested, log size, ceiling ("unread", None for none, or bytes), code draft, new form
FORM_CASES = [
    (10, 10, 1000, False, True),
    (None, 10, 1000, False, False),
    (10, 10, 1000, True, False),
    (10, 10, "unread", False, False),
    (10, 10, None, False, True),
    (10**9, 10**9, None, False, True),
    (10, 0, 999, False, False),
    (10, 10, 999, False, False),
    (10, 10, 1000, False, True),
    (497, 10**6, 1000, False, True),
    (498, 10**6, 1000, False, False),
    (10**6, 497, 1000, False, True),
    (10**6, 498, 1000, False, False),
    (497, 10**6, 1001, False, True),
    (498, 10**6, 1001, False, False),
    (10**9, None, 1000, False, True),
    (10**9, None, 999, False, False),
    (1, 0, 1000, False, True),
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


@pytest.mark.parametrize(("requested", "size", "limit", "draft", "want"), FORM_CASES)
def test_the_form_decision(
    requested: int | None, size: int | None, limit: Any, draft: bool, want: bool
) -> None:
    from omnimarket.nodes.node_lab_work_unit_effect.handlers import (
        HandlerLabWorkUnitEffect,
    )
    from omnimarket.nodes.node_lab_work_unit_effect.models import (
        ModelLabWorkOutputFormRequest,
        ModelProducerCeiling,
    )

    ceiling = (
        None if limit == "unread" else ModelProducerCeiling(max_request_size=limit)
    )
    request = ModelLabWorkOutputFormRequest(
        requested_bytes=requested,
        log_size=size,
        ceiling=ceiling,
        declared_default=_DECLARED,
        code_draft=draft,
    )
    assert HandlerLabWorkUnitEffect.choose_form(request).new_form is want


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
