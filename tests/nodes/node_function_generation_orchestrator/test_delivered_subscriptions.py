# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The contracts that are delivered subscribe to what the loop needs to hear (OMN-28637).

A message reaches a node only when the node's own ``contract.yaml``, read from the installed
package, subscribes to the topic its routing names for that message.
"""

from __future__ import annotations

from datetime import timedelta
from functools import cache
from importlib.resources import files
from typing import Any

import pytest
import yaml
from pydantic import BaseModel

from omnimarket.models.delegation.wire.model_delegation_request import (
    ModelDelegationRequest,
)
from omnimarket.models.function_generation import (
    EnumRunOutcome,
    ModelGenerationAnswered,
    ModelGenerationCallSent,
    ModelGenerationEnded,
    ModelTestRunRequest,
)
from tests.nodes.node_function_generation_orchestrator.loop_bus import LoopBus, tick
from tests.nodes.node_function_generation_reducer.generation_fixtures import (
    AT,
    RIGHT,
    answer,
    run_request,
    run_tests,
)

pytestmark = pytest.mark.unit

_REDUCER = "node_function_generation_reducer"
_ORCHESTRATOR = "node_function_generation_orchestrator"
_COMPLETED = "onex.evt.omnibase-infra.delegation-completed.v1"


@cache
def _delivered(node: str) -> dict[str, Any]:
    text = files(f"omnimarket.nodes.{node}").joinpath("contract.yaml").read_text()
    return yaml.safe_load(text)


def _hears(node: str, message: type[BaseModel]) -> bool:
    contract = _delivered(node)
    topics = [
        h["topic"]
        for h in contract["handler_routing"]["handlers"]
        if h["event_model"]["name"] == message.__name__
    ]
    assert topics, f"{node} routes no {message.__name__}"
    return set(topics) <= set(contract["event_bus"]["subscribe_topics"])


class _AsDelivered(LoopBus):
    def _reduce(self, message: Any) -> list[BaseModel]:
        if isinstance(message, ModelGenerationCallSent) and not _hears(
            _REDUCER, ModelGenerationCallSent
        ):
            return []
        return super()._reduce(message)


def test_a_deadline_counts_from_the_sending_the_reducer_hears_of() -> None:
    bus = _AsDelivered()
    calls = [m for m in bus.deliver(run_request()) if hasattr(m, "correlation_id")]
    waiting = {m.correlation_id for m in calls if isinstance(m, ModelTestRunRequest)}
    assert waiting, "the run sent no call"

    # The first tick comes after the stored time of the call: it must end the wait.
    left = bus.deliver(tick(AT + timedelta(seconds=61), 0))

    resent = {
        m.correlation_id for m in left if isinstance(m, ModelTestRunRequest)
    } - waiting
    assert resent, "a call past its stored time was not ended by the first tick"


def test_every_answer_of_the_model_reaches_the_loop() -> None:
    assert _COMPLETED in _delivered(_ORCHESTRATOR)["event_bus"]["subscribe_topics"], (
        "the orchestrator does not subscribe the completed delegation"
    )
    assert _hears(_ORCHESTRATOR, ModelGenerationAnswered), (
        "the orchestrator does not hear the answer it routes"
    )
    bus = LoopBus()
    left = bus.deliver(run_request())
    ended: list[ModelGenerationEnded] = []
    names: dict[str, str] = {}
    while left and not ended:
        for m in left:
            if type(m).__name__.removeprefix("Model") == "GenerationTaskRequested":
                names[str(m.task_correlation_id)] = m.function
        item = left.pop(0)
        if isinstance(item, ModelGenerationEnded):
            ended.append(item)
        elif isinstance(item, ModelTestRunRequest):
            left.extend(bus.deliver(run_tests(item)))
        elif isinstance(item, ModelDelegationRequest):
            body = RIGHT[names[str(item.correlation_id)]]
            result = answer(item.correlation_id, body)
            if _COMPLETED in _delivered(_ORCHESTRATOR)["event_bus"]["subscribe_topics"]:
                reply = ModelGenerationAnswered.model_validate(result.model_dump())
                left.extend(bus.deliver(reply))
    assert [e.outcome for e in ended] == [EnumRunOutcome.TESTS_PASSED]
