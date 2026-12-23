# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""An expected field names a nested value by its path (OMN-28227 AC2)."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import JsonValue

from omnimarket.handlers.chain_scenarios.assertions import fields_match
from omnimarket.handlers.chain_scenarios.errors import EnumChainAssertionCode
from tests.chains.scenarios.fixture_contracts import (
    IN,
    OPENED,
    case,
    event,
    node,
    opened,
    route,
    verdict,
)

pytestmark = pytest.mark.unit

_PAYLOAD = opened(7).model_dump(mode="json")


@pytest.mark.parametrize(
    "fields",
    [
        {"state.state": "READY", "state.number": 7},
        {"steps[].kind": ["arm", "read"]},
        {"skipped[].kind": []},
        {"state": {"state": "READY", "number": 7}},
    ],
)
def test_a_stated_path_matches_the_value_it_names(fields: dict[str, JsonValue]) -> None:
    assert fields_match(_PAYLOAD, fields)


def test_a_key_that_is_present_is_compared_as_it_is_spelled() -> None:
    assert fields_match({"a.b": 1}, {"a.b": 1})
    assert not fields_match({"a.b": 2}, {"a.b": 1})


@pytest.mark.parametrize(
    "fields",
    [
        {"state.state": "PARKED"},
        {"state.missing": None},
        {"missing.state": "READY"},
        {"state.state.deeper": "READY"},
        {"steps[].kind": ["arm"]},
        {"steps[].missing": [None, None]},
        {"missing[].kind": []},
        {"state[].kind": []},
    ],
)
def test_a_wrong_or_absent_nested_value_does_not_match(
    fields: dict[str, JsonValue],
) -> None:
    assert not fields_match(_PAYLOAD, fields)


@pytest.mark.parametrize(
    ("fields", "code"),
    [
        ({"state.state": "READY", "steps[].kind": ["arm", "read"]}, None),
        ({"state.state": "PARKED"}, EnumChainAssertionCode.EVENT_FIELDS),
        ({"steps[].kind": ["read", "arm"]}, EnumChainAssertionCode.EVENT_FIELDS),
    ],
)
async def test_a_wrong_nested_value_fails_the_case(
    tmp_path: Path,
    fields: dict[str, JsonValue],
    code: EnumChainAssertionCode | None,
) -> None:
    subject = node(
        tmp_path, [route("HandlerOpened", IN)], (case(event(OPENED, **fields)),)
    )
    assert await verdict(subject) is code
