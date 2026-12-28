# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The node is found by discovery: entry point, packaged contract, handler and topics."""

from __future__ import annotations

from importlib import import_module
from importlib.metadata import EntryPoint, entry_points
from importlib.resources import files
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.models.ci_overflow import ModelOverflowDecision
from omnimarket.nodes.node_ci_overflow_compute.protocols.protocol_ci_overflow_compute import (
    ProtocolCiOverflowCompute,
)
from tests.nodes.node_ci_overflow_compute.test_ci_overflow_decision import (
    LONG_AGO,
    TWO_OVER,
    _request,
)

pytestmark = pytest.mark.unit

NODE = "node_ci_overflow_compute"
HANDLER = "HandlerCiOverflowCompute"
RECORDS = "omnimarket.models.ci_overflow"
COMMAND = "onex.cmd.omnimarket.ci-overflow-decide.v1"
DECIDED = "onex.evt.omnimarket.ci-overflow-decided.v1"


def _nodes() -> list[EntryPoint]:
    return list(entry_points(group="onex.nodes"))


def _contract(package: str) -> str:
    return (files(package) / "contract.yaml").read_text(encoding="utf-8")


def _discover(found: list[EntryPoint], read: Any) -> Any:
    """Return the handler class of the node, or fail with a named assertion."""
    matches = [item for item in found if item.name == NODE]
    assert len(matches) == 1, "entry point of the node is missing"
    contract = yaml.safe_load(read(matches[0].value))
    declared = contract["handler_routing"]["handlers"][0]
    assert declared["handler"]["name"] == HANDLER, "contract names another class"
    assert declared["input_model"] == f"{RECORDS}.ModelOverflowDecisionRequest"
    assert declared["output_model"] == f"{RECORDS}.ModelOverflowDecision"
    assert contract["event_bus"]["subscribe_topics"] == [COMMAND], "command topic"
    assert contract["event_bus"]["publish_topics"] == [DECIDED], "answer topic"
    assert contract["terminal_event"] == DECIDED, "terminal topic"
    return getattr(import_module(declared["handler"]["module"]), HANDLER)


def _check_protocol(handler: Any) -> None:
    request = _request(TWO_OVER, LONG_AGO)
    instance = handler()
    assert isinstance(instance, ProtocolCiOverflowCompute), "protocol is not met"
    handled = instance.handle(request)
    assert isinstance(handled, ModelOverflowDecision)
    assert instance.decide(request) == handled, "decide and handle differ"


def test_ci_overflow_decision_is_discovered() -> None:
    _check_protocol(_discover(_nodes(), _contract))


def test_ci_overflow_decision_discovery_refuses_missing_entry_point() -> None:
    without = [item for item in _nodes() if item.name != NODE]
    with pytest.raises(AssertionError, match="entry point"):
        _discover(without, _contract)


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        (f"name: {HANDLER}", "name: HandlerSomethingElse", "another class"),
        (f"  - {COMMAND}\n  publish_topics", "  - none\n  publish_topics", "command"),
        (f"  - {DECIDED}\nterminal", "  - none\nterminal", "answer topic"),
        (f"terminal_event: {DECIDED}", "terminal_event: none", "terminal"),
    ],
)
def test_ci_overflow_decision_discovery_refuses_planted_contract(
    old: str, new: str, message: str
) -> None:
    text = _contract(f"omnimarket.nodes.{NODE}")
    assert old in text
    with pytest.raises(AssertionError, match=message):
        _discover(_nodes(), lambda _: text.replace(old, new))


def test_ci_overflow_decision_discovery_needs_the_packaged_contract(
    tmp_path: Path,
) -> None:
    """A package installed without its contract is not found, whatever the source holds."""
    with pytest.raises(FileNotFoundError):
        _discover(_nodes(), lambda _: (tmp_path / "contract.yaml").read_text())


def test_ci_overflow_decision_protocol_refuses_planted_handlers() -> None:
    good = _discover(_nodes(), _contract)

    class NoMethod:
        def handle(self, request: Any) -> Any:
            return good().handle(request)

    class Differs(good):
        def decide(self, request: Any) -> Any:
            answer = good.decide(self, request)
            return answer.model_copy(update={"day_limit": answer.day_limit + 1})

        def handle(self, request: Any) -> Any:
            return good.decide(self, request)

    with pytest.raises(AssertionError, match="protocol"):
        _check_protocol(NoMethod)
    with pytest.raises(AssertionError, match="differ"):
        _check_protocol(Differs)
