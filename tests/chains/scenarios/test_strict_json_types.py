# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A stated value matches only a found value of the same JSON type (OMN-28227 AC6).

The rule follows JSON Schema equality: a boolean is not a number, and numbers are
one type compared by their mathematical value, so 1 and 1.0 are the same number.
A null is a value; an absent field is not one.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from omnibase_core.enums.enum_chain_scenario_reading import EnumChainScenarioReading
from omnibase_core.models.contracts.subcontracts.model_chain_scenario_failure_event import (
    ModelChainScenarioFailureEvent,
)
from pydantic import JsonValue

from omnimarket.handlers.chain_scenarios.assertions import fields_match
from omnimarket.handlers.chain_scenarios.errors import EnumChainAssertionCode
from tests.chains.scenarios.fixture_contracts import (
    OPENED,
    case,
    event,
    node,
    route,
    verdict,
)

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    ("found", "stated"),
    [
        # top level
        (True, 1),
        (1, True),
        (False, 0),
        (0, False),
        (True, 1.0),
        # inside lists
        ([True], [1]),
        ([1, 0], [1, False]),
        ([[1]], [[True]]),
        # inside objects, and objects inside lists
        ({"b": 1}, {"b": True}),
        ({"b": {"c": True}}, {"b": {"c": 1}}),
        ([{"b": False}], [{"b": 0}]),
        # a number is not text, and null is not a value of another type
        (1, "1"),
        ("1", 1),
        (True, "true"),
        (None, 0),
        (None, False),
        (0, None),
        ("", None),
        ([None], [0]),
        # shape
        ({"b": 1}, {"b": 1, "c": None}),
        ({"b": 1, "c": None}, {"b": 1}),
        ([1], [1, 1]),
        ([], {}),
        (1.5, 1),
    ],
)
def test_a_value_of_another_json_type_does_not_match(
    found: JsonValue, stated: JsonValue
) -> None:
    assert not fields_match({"a": found}, {"a": stated})


@pytest.mark.parametrize(
    ("found", "stated"),
    [
        (1, 1),
        (1.0, 1),
        (1, 1.0),
        (True, True),
        (False, False),
        (None, None),
        ("1", "1"),
        ([1, True, None], [1, True, None]),
        ({"b": [{"c": 2}]}, {"b": [{"c": 2.0}]}),
    ],
)
def test_the_same_json_value_matches(found: JsonValue, stated: JsonValue) -> None:
    assert fields_match({"a": found}, {"a": stated})


@pytest.mark.parametrize(
    ("payload", "fields"),
    [
        ({}, {"a": None}),
        ({"a": {}}, {"a.b": None}),
        ({"a": [{}]}, {"a[].b": [None]}),
    ],
)
def test_a_missing_field_does_not_answer_null(
    payload: dict[str, JsonValue], fields: dict[str, JsonValue]
) -> None:
    assert not fields_match(payload, fields)


@pytest.mark.parametrize(
    ("payload", "fields"),
    [
        ({"a": {"b": 1}}, {"a.b": True}),
        ({"a": [{"b": True}]}, {"a[].b": [1]}),
    ],
)
def test_a_value_named_by_path_is_compared_by_type(
    payload: dict[str, JsonValue], fields: dict[str, JsonValue]
) -> None:
    assert not fields_match(payload, fields)


@pytest.mark.parametrize(
    ("fields", "code"),
    [
        ({"state.number": 1}, None),
        ({"state.number": True}, EnumChainAssertionCode.EVENT_FIELDS),
        (
            {"state": {"state": "READY", "number": True}},
            EnumChainAssertionCode.EVENT_FIELDS,
        ),
    ],
)
async def test_the_judge_fails_a_case_that_states_true_where_the_node_answers_one(
    tmp_path: Path,
    fields: dict[str, JsonValue],
    code: EnumChainAssertionCode | None,
) -> None:
    chosen = case(event(OPENED, **fields))
    chosen = chosen.model_copy(
        update={"input": chosen.input.model_copy(update={"payload": {"number": 1}})}
    )
    subject = node(tmp_path, [route("HandlerOpened")], (chosen,))
    assert await verdict(subject) is code


def test_tuple_and_list_remain_distinct() -> None:
    assert not fields_match({"a": (1,)}, {"a": [1]})
    assert not fields_match({"a": [1]}, {"a": (1,)})
    assert not fields_match({"a": (True,)}, {"a": (1,)})


@pytest.mark.parametrize(
    ("discriminator", "expected_failure"),
    [(False, None), (0, "zero"), (0.0, "zero"), (1, None)],
)
async def test_same_topic_failure_requires_a_typed_match(
    tmp_path: Path, discriminator: JsonValue, expected_failure: str | None
) -> None:
    chosen = case(event(OPENED, **{"state.number": 0}))
    chosen = chosen.model_copy(
        update={"input": chosen.input.model_copy(update={"payload": {"number": 0}})}
    )
    subject = node(tmp_path, [route("HandlerOpened")], (chosen,))
    failure = ModelChainScenarioFailureEvent(
        name="zero", topic=OPENED, discriminators={"state.number": discriminator}
    )
    subject.scenario = subject.scenario.model_copy(update={"failures": (failure,)})
    run = await subject.run(chosen)
    (seen,) = run.events
    assert seen.failure == expected_failure
    if expected_failure is None:
        assert not run.ledger_rows
        assert not run.readings
    else:
        (row,) = run.ledger_rows
        assert row.failure == expected_failure
        assert run.readings == {subject.name: EnumChainScenarioReading.NOT_WORKING}
