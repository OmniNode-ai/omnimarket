# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A node that answers one input with several events is judged event by event."""

from __future__ import annotations

from pathlib import Path

import pytest
from omnibase_core.enums.enum_chain_scenario_break import EnumChainScenarioBreak
from omnibase_core.models.contracts.subcontracts.model_chain_scenario_expected_event import (
    ModelChainScenarioExpectedEvent,
)

from omnimarket.handlers.chain_scenarios.errors import EnumChainAssertionCode
from omnimarket.handlers.chain_scenarios.runner import ChainScenarioNode
from tests.chains.scenarios.fixture_contracts import (
    MODULE,
    OPENED,
    READ,
    STAMPED,
    case,
    event,
    node,
    route,
    verdict,
)

pytestmark = pytest.mark.unit

_C = EnumChainAssertionCode
_B = EnumChainScenarioBreak


def _fanout(
    tmp_path: Path, *expected: ModelChainScenarioExpectedEvent
) -> ChainScenarioNode:
    return node(tmp_path, [route("HandlerFanout")], (case(*expected),))


async def test_each_event_of_the_answer_is_judged_on_its_topic_and_fields(
    tmp_path: Path,
) -> None:
    subject = _fanout(tmp_path, event(READ, number=7), event(OPENED))
    assert await verdict(subject) is None


async def test_a_wrong_field_on_a_later_event_is_red(tmp_path: Path) -> None:
    subject = _fanout(
        tmp_path, event(READ, number=7), event(OPENED, **{"state.number": 8})
    )
    assert await verdict(subject) is _C.EVENT_FIELDS


async def test_an_event_the_case_does_not_state_is_red(tmp_path: Path) -> None:
    subject = _fanout(tmp_path, event(OPENED))
    assert await verdict(subject) is _C.EVENT_ORDER


async def test_the_wrong_correlation_id_break_turns_the_answer_red(
    tmp_path: Path,
) -> None:
    """The events state no id of their own, so the check reads their envelopes."""
    subject = _fanout(tmp_path, event(READ), event(OPENED))
    assert await verdict(subject, _B.WRONG_CORRELATION_ID) is _C.CORRELATION


async def test_dropping_the_success_event_of_the_answer_is_red(
    tmp_path: Path,
) -> None:
    subject = _fanout(tmp_path, event(READ), event(OPENED))
    assert await verdict(subject, _B.DROP_TERMINAL_PUBLISH) is _C.EVENT_ORDER


async def test_a_model_declared_for_another_topic_is_not_applied(
    tmp_path: Path,
) -> None:
    other_topic = {
        **route("HandlerFanout"),
        "topic": STAMPED,
        "event_model": {"module": MODULE, "name": "ModelFixtureStamped"},
    }
    subject = node(
        tmp_path,
        [other_topic, route("HandlerFanout")],
        (case(event(READ), event(OPENED)),),
    )
    assert await verdict(subject) is None


async def test_a_golden_still_ends_on_the_success_event(tmp_path: Path) -> None:
    subject = node(
        tmp_path,
        [route("HandlerFanout")],
        (case(event(READ), event(OPENED)),),
        success_topic=READ,
    )
    assert await verdict(subject) is _C.EVENT_ORDER


async def test_a_payload_that_names_another_correlation_id_is_red(
    tmp_path: Path,
) -> None:
    subject = node(
        tmp_path,
        [route("HandlerWrongStamp")],
        (case(event(STAMPED)),),
        success_topic=STAMPED,
    )
    assert await verdict(subject) is _C.CORRELATION
