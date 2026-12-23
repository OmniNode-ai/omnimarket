# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A scenario judges a node that answers with several events (OMN-28227 AC1)."""

from __future__ import annotations

from pathlib import Path

import pytest
from omnibase_core.enums.enum_chain_scenario_break import EnumChainScenarioBreak

from omnimarket.handlers.chain_scenarios.assertions import assert_scenario
from omnimarket.handlers.chain_scenarios.errors import EnumChainAssertionCode
from omnimarket.handlers.chain_scenarios.model_chain_scenario_overlay import (
    load_overlay,
)
from omnimarket.handlers.chain_scenarios.runner import ChainScenarioNode
from tests.chains.scenarios.fixture_contracts import (
    CLOSED,
    IN,
    OPENED,
    READ,
    STAMPED,
    case,
    event,
    node,
    route,
    verdict,
)
from tests.chains.scenarios.recorded_trial.run_node import write_contract

pytestmark = pytest.mark.unit

_C = EnumChainAssertionCode
_B = EnumChainScenarioBreak


def _fanout(tmp_path: Path, *expected: object, handler: str = "HandlerFanout"):  # type: ignore[no-untyped-def]
    return node(tmp_path, [route(handler, IN)], (case(*expected),))  # type: ignore[arg-type]


async def test_each_event_of_the_answer_is_judged_on_its_topic_and_fields(
    tmp_path: Path,
) -> None:
    subject = _fanout(tmp_path, event(READ, number=7), event(OPENED))
    assert await verdict(subject) is None


async def test_a_wrong_field_on_the_second_event_is_red(tmp_path: Path) -> None:
    subject = _fanout(
        tmp_path, event(READ, number=7), event(OPENED, **{"state.number": 8})
    )
    assert await verdict(subject) is _C.EVENT_FIELDS


async def test_a_missing_event_is_red(tmp_path: Path) -> None:
    subject = _fanout(tmp_path, event(OPENED))
    assert await verdict(subject) is _C.EVENT_ORDER


async def test_a_command_of_the_nodes_own_passes_and_the_wrong_id_break_is_red(
    tmp_path: Path,
) -> None:
    """The command's payload id is its own; the chain id travels on the envelope."""
    subject = _fanout(tmp_path, event(READ), handler="HandlerCommandOnly")
    assert await verdict(subject) is None
    assert await verdict(subject, _B.WRONG_CORRELATION_ID) is _C.CORRELATION


async def test_a_golden_that_states_the_success_event_must_end_on_it(
    tmp_path: Path,
) -> None:
    subject = node(
        tmp_path,
        [route("HandlerFanout", IN)],
        (case(event(READ), event(OPENED)),),
        success_topic=READ,
    )
    assert await verdict(subject) is _C.EVENT_ORDER


async def test_dropping_the_last_expected_event_is_red(tmp_path: Path) -> None:
    """The chain's last event is dropped though it is no terminal of the node."""
    subject = node(
        tmp_path,
        [route("HandlerFanout", IN)],
        (case(event(READ), event(OPENED)),),
        success_topic=CLOSED,
    )
    assert await verdict(subject) is None
    assert await verdict(subject, _B.DROP_TERMINAL_PUBLISH) is _C.EVENT_ORDER


async def test_an_event_that_states_another_id_in_its_payload_is_still_red(
    tmp_path: Path,
) -> None:
    """Only a command has an id of its own; an event's payload id is the chain's."""
    subject = node(
        tmp_path,
        [route("HandlerWrongStamp", IN)],
        (case(event(STAMPED)),),
        success_topic=STAMPED,
    )
    assert await verdict(subject) is _C.CORRELATION


@pytest.mark.parametrize(
    "recorded",
    ["node_pr_landing_orchestrator", "node_goal_verification_orchestrator"],
)
async def test_the_recorded_orchestrator_cases_pass_on_correct_code(
    recorded: str, tmp_path: Path
) -> None:
    subject = ChainScenarioNode(write_contract(recorded, tmp_path), load_overlay())
    assert subject.scenario.cases
    for chosen in subject.scenario.cases:
        run = await subject.run(chosen)
        assert_scenario(run, chosen, subject.scenario)
