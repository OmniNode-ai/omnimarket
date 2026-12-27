# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-19260: every step of the delegation path says whether it may run twice.

The bus delivers a record again when its handler raised or was cut by a stop. A
delivery lost on the delegation path loses a caller's run, and a second run of a
step that calls a model charges twice, so no step may leave the answer unsaid.

The path is read from the contracts: the three nodes that take a delegation or
report it to the caller, and every node that takes a command one of them, or
one of its steps, publishes. A new step is on the path as soon as its command
is published, and this test fails until it declares ``failed_delivery``.

A step added by this test lives in this package. A step of another package on
the same path declares in its own repository.
"""

from __future__ import annotations

from importlib.resources import files

import pytest
import yaml

pytestmark = pytest.mark.unit

# node_delegate_skill_orchestrator takes the caller's request and publishes the
# final event. Its command to node_delegation_orchestrator is published by its
# dispatch port, not listed in publish_topics, so that node is a root too.
# node_delegated_code_edit_orchestrator drives delegation turns of its own.
ROOTS = (
    "node_delegate_skill_orchestrator",
    "node_delegation_orchestrator",
    "node_delegated_code_edit_orchestrator",
)

# True: deliver again, something removes the double. False: a second run would
# pay a model provider again and nothing removes that.
EXPECTED = {
    "node_delegate_skill_orchestrator": True,
    "node_delegation_orchestrator": True,
    "node_delegation_routing_reducer": True,
    "node_delegation_quality_gate_reducer": True,
    "node_llm_delegation_call_effect": False,
    "node_delegated_code_edit_orchestrator": False,
}


def _contracts() -> dict[str, dict[str, object]]:
    found: dict[str, dict[str, object]] = {}
    for node in files("omnimarket.nodes").iterdir():
        contract = node.joinpath("contract.yaml")
        if contract.is_file():
            loaded = yaml.safe_load(contract.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                found[node.name] = loaded
    return found


def _topics(contract: dict[str, object], key: str) -> set[str]:
    event_bus = contract.get("event_bus")
    declared = event_bus.get(key) if isinstance(event_bus, dict) else None
    return {topic for topic in declared or [] if isinstance(topic, str)}


def _delegation_path(contracts: dict[str, dict[str, object]]) -> set[str]:
    path = set(ROOTS)
    pending = list(ROOTS)
    while pending:
        published = _topics(contracts[pending.pop()], "publish_topics")
        commands = {topic for topic in published if topic.startswith("onex.cmd.")}
        for node, contract in contracts.items():
            if node not in path and commands & _topics(contract, "subscribe_topics"):
                path.add(node)
                pending.append(node)
    return path


CONTRACTS = _contracts()


def test_the_path_is_the_steps_that_were_read() -> None:
    assert _delegation_path(CONTRACTS) == set(EXPECTED), (
        "the delegation path changed: read what a second run of each new step "
        "repeats, declare failed_delivery on it, then list it here"
    )


@pytest.mark.parametrize("node", sorted(_delegation_path(CONTRACTS)))
def test_every_step_of_the_path_declares_failed_delivery(node: str) -> None:
    declared = CONTRACTS[node].get("failed_delivery")
    assert isinstance(declared, dict), f"{node} leaves a second delivery unsaid"
    assert set(declared) == {"redeliver", "reason"}
    assert declared["redeliver"] is EXPECTED.get(node)
    assert str(declared["reason"]).startswith("A second run ")
