# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27778: the located response keeps the exact graded span.

A parent move that carries an optional child move used to be accepted by the
gate and then re-scanned, so the caller received only the child. Ambiguity
(a nested conforming alternative, or a duplicate key) is refused in the first
parse with a typed refusal that still names the parent move and its span.
"""

from __future__ import annotations

import json

import pytest

from omnimarket.delegation import response_contract_conformance as conf

CONTRACT: dict[str, object] = {
    "type": "object",
    "required": ["move"],
    "properties": {
        "move": {"enum": ["left", "right", "up", "down"]},
        "child": {
            "type": "object",
            "properties": {"move": {"enum": ["left", "right", "up", "down"]}},
        },
    },
}

PREAMBLE = "Reasoning: pick a direction. Final: "

# (parent move, child move) synthetic nested cases; the child always differs.
NESTED_CASES = [
    ("left", "right"),
    ("right", "left"),
    ("up", "down"),
    ("down", "up"),
    ("left", "up"),
    ("right", "down"),
]

DUPLICATE_SPANS = [
    '{"move": "left", "move": "right"}',
    '{"move": "up", "move": "up"}',
    '{"move": "down", "child": {"move": "left", "move": "right"}}',
]


def _nested_span(parent: str, child: str) -> str:
    return json.dumps({"move": parent, "child": {"move": child}})


@pytest.mark.unit
@pytest.mark.parametrize(("parent", "child"), NESTED_CASES)
def test_graded_span_preserved_nested(parent: str, child: str) -> None:
    span = _nested_span(parent, child)
    with pytest.raises(conf.ResponseAmbiguityError) as raised:
        conf.locate_schema_conforming_json(PREAMBLE + span, CONTRACT)
    refusal = raised.value
    assert refusal.kind is conf.EnumResponseAmbiguityKind.NESTED_ALTERNATIVE
    assert refusal.span == span
    assert refusal.value == {"move": parent, "child": {"move": child}}


@pytest.mark.unit
@pytest.mark.parametrize("span", DUPLICATE_SPANS)
def test_graded_span_preserved_duplicate_keys(span: str) -> None:
    with pytest.raises(conf.ResponseAmbiguityError) as raised:
        conf.locate_schema_conforming_json(PREAMBLE + span, CONTRACT)
    assert raised.value.kind is conf.EnumResponseAmbiguityKind.DUPLICATE_KEY
    assert raised.value.span == span


@pytest.mark.unit
@pytest.mark.parametrize(("parent", "child"), NESTED_CASES)
def test_ambiguous_response_rejected_first_parse_nested(
    parent: str, child: str
) -> None:
    # Never accepted-then-rescanned: the child is never returned as the answer.
    try:
        conf.locate_schema_conforming_json(
            PREAMBLE + _nested_span(parent, child), CONTRACT
        )
    except conf.ResponseAmbiguityError:
        return
    pytest.fail("ambiguous nested response was accepted")


@pytest.mark.unit
@pytest.mark.parametrize("span", DUPLICATE_SPANS)
def test_ambiguous_response_rejected_first_parse_duplicate(span: str) -> None:
    with pytest.raises(conf.ResponseAmbiguityError):
        conf.locate_schema_conforming_json(span, CONTRACT)


@pytest.mark.unit
def test_unambiguous_response_unchanged_single() -> None:
    located = conf.locate_schema_conforming_json(PREAMBLE + '{"move": "up"}', CONTRACT)
    assert located == ({"move": "up"}, True)


@pytest.mark.unit
def test_unambiguous_response_unchanged_draft_then_answer() -> None:
    located = conf.locate_schema_conforming_json(
        'draft {"move": "left"} final {"move": "down"}', CONTRACT
    )
    assert located == ({"move": "down"}, True)


@pytest.mark.unit
def test_unambiguous_response_unchanged_nonconforming_child() -> None:
    span = '{"move": "up", "child": {"other": 1}}'
    located = conf.locate_schema_conforming_json(PREAMBLE + span, CONTRACT)
    assert located is not None
    assert located[0] == {"move": "up", "child": {"other": 1}}


@pytest.mark.unit
def test_unambiguous_response_unchanged_wrapper_still_found() -> None:
    wrapped = {"type": "object", "required": ["move"], "additionalProperties": False}
    located = conf.locate_schema_conforming_json(
        '{"result": {"move": "right"}}', wrapped
    )
    assert located == ({"move": "right"}, True)


@pytest.mark.unit
def test_unambiguous_response_unchanged_nonconforming_returns_last_parsed() -> None:
    located = conf.locate_schema_conforming_json('{"move": "sideways"}', CONTRACT)
    assert located == ({"move": "sideways"}, True)
    assert conf.locate_schema_conforming_json("no json here", CONTRACT) is None
