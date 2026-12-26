# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The recorded orchestrator cases through each node's real handler (OMN-28227).

Then one small fixture case per rule: where a golden case may end, what the dropped
terminal drops, and which correlation id each event must carry.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from omnibase_core.enums.enum_chain_scenario_break import EnumChainScenarioBreak

from omnimarket.handlers.chain_scenarios.assertions import assert_scenario
from omnimarket.handlers.chain_scenarios.errors import (
    ChainScenarioAssertionError,
    EnumChainAssertionCode,
)
from omnimarket.handlers.chain_scenarios.runner import ChainScenarioNode
from tests.chains.scenarios.fixture_contracts import (
    OPENED,
    OWN_ID,
    READ,
    SEND,
    STAMPED,
    case,
    event,
    node,
    route,
    verdict,
)
from tests.chains.scenarios.recorded_trial.loader import (
    recorded_document,
    recorded_node,
)

pytestmark = pytest.mark.unit

_C = EnumChainAssertionCode
_B = EnumChainScenarioBreak

_ORCHESTRATORS = (
    "node_goal_verification_orchestrator",
    "node_pr_landing_orchestrator",
)
_CASES = [
    (name, recorded["case_name"])
    for name in _ORCHESTRATORS
    for recorded in recorded_document(name)["chain_scenarios"]["cases"]
]


def test_several_events_covers_the_recorded_orchestrator_cases() -> None:
    assert [name for name, _ in _CASES].count(_ORCHESTRATORS[0]) == 7
    assert [name for name, _ in _CASES].count(_ORCHESTRATORS[1]) == 3


async def _judge(
    subject: ChainScenarioNode, chosen: Any, injected: EnumChainScenarioBreak | None
) -> str | None:
    run = await subject.run(chosen, injected)
    try:
        assert_scenario(run, chosen, subject.scenario)
    except ChainScenarioAssertionError as exc:
        return f"{exc.code.value}: {exc}"
    return None


@pytest.mark.parametrize(("node_name", "case_name"), _CASES)
async def test_several_events_recorded_case_holds_and_each_break_turns_it_red(
    tmp_path: Path, node_name: str, case_name: str
) -> None:
    subject = recorded_node(node_name, tmp_path)
    (chosen,) = [c for c in subject.scenario.cases if c.case_name == case_name]
    assert await _judge(subject, chosen, None) is None
    for injected in chosen.breaks:
        assert await _judge(subject, chosen, injected) is not None, injected.value


# --- one small case for each row of the rule table ------------------------------------


def _sends(tmp_path: Path, **command_fields: str) -> ChainScenarioNode:
    """A golden that ends on a command the contract publishes.

    The success topic is one the case does not state, so only the last stated topic
    can turn the dropped-terminal break red.
    """
    expected = (event(OPENED), event(SEND, **command_fields))
    return node(
        tmp_path, [route("HandlerSends")], (case(*expected),), success_topic=READ
    )


async def test_several_events_golden_may_end_on_a_published_command(
    tmp_path: Path,
) -> None:
    subject = _sends(tmp_path, correlation_id=OWN_ID)
    assert await verdict(subject) is None


async def test_several_events_golden_may_not_end_on_another_event(
    tmp_path: Path,
) -> None:
    expected = (event(OPENED), event(STAMPED))
    subject = node(tmp_path, [route("HandlerEndsOnAnEvent")], (case(*expected),))
    assert await verdict(subject) is _C.EVENT_ORDER


async def test_several_events_dropping_the_last_stated_command_is_red(
    tmp_path: Path,
) -> None:
    subject = _sends(tmp_path, correlation_id=OWN_ID)
    assert await verdict(subject, _B.DROP_TERMINAL_PUBLISH) is _C.EVENT_ORDER


async def test_several_events_a_wrong_stated_id_is_red(tmp_path: Path) -> None:
    subject = _sends(tmp_path, correlation_id="00000000-0000-4000-8000-000000000bad")
    assert await verdict(subject) is _C.EVENT_FIELDS


async def test_several_events_an_own_id_the_case_does_not_state_is_red(
    tmp_path: Path,
) -> None:
    subject = _sends(tmp_path)
    assert await verdict(subject) is _C.CORRELATION


@pytest.mark.parametrize("stated", [{"correlation_id": OWN_ID}, {"number": 7}])
async def test_several_events_wrong_correlation_id_on_a_command_is_red(
    tmp_path: Path, stated: dict[str, str]
) -> None:
    subject = _sends(tmp_path, **stated)
    assert await verdict(subject, _B.WRONG_CORRELATION_ID) is not None


async def test_several_events_an_envelope_under_another_id_is_red(
    tmp_path: Path,
) -> None:
    """The payload states the node's own id rightly; only the envelope is wrong."""
    subject = _sends(tmp_path, correlation_id=OWN_ID)
    (chosen,) = subject.scenario.cases
    run = await subject.run(chosen)
    assert_scenario(run, chosen, subject.scenario)
    first, command = run.events
    wrong = command.model_copy(
        update={"envelope_correlation_id": "00000000-0000-4000-8000-000000000bad"}
    )
    with pytest.raises(ChainScenarioAssertionError) as raised:
        assert_scenario(
            run.model_copy(update={"events": (first, wrong)}), chosen, subject.scenario
        )
    assert raised.value.code is _C.CORRELATION
