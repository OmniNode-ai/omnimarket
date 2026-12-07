# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The transition node and the change-triggered regression node on dev are two nodes: distinct name, entry point and topics."""

from __future__ import annotations

from pathlib import Path

import yaml

NODES = Path(__file__).resolve().parents[2] / "src" / "omnimarket" / "nodes"
TRANSITION = "node_delegation_check_transition_effect"
CHANGE = "node_delegation_check_regression_effect"


def _contract(node: str) -> dict[str, object]:
    return yaml.safe_load((NODES / node / "contract.yaml").read_text(encoding="utf-8"))


def _published(contract: dict[str, object]) -> set[str]:
    bus = contract["event_bus"]
    assert isinstance(bus, dict)
    return set(bus["publish_topics"])


def _collisions(first: dict[str, object], second: dict[str, object]) -> set[str]:
    """What the two contracts both publish, plus their name when it is the same."""
    shared = _published(first) & _published(second)
    if first["node_name"] == second["node_name"]:
        shared.add(str(first["node_name"]))
    return shared


def test_the_transition_node_and_the_change_node_do_not_collide() -> None:
    assert (NODES / TRANSITION).is_dir()
    assert (NODES / CHANGE).is_dir()
    assert _collisions(_contract(TRANSITION), _contract(CHANGE)) == set()


def test_pyproject_registers_each_node_once() -> None:
    text = (NODES.parents[2] / "pyproject.toml").read_text(encoding="utf-8")
    for node in (TRANSITION, CHANGE):
        assert text.count(f'{node} = "omnimarket.nodes.{node}"') == 1


def test_the_collision_check_refuses_a_planted_overlap() -> None:
    """Positive control: a contract that took the other node's name and a topic is reported."""
    planted = dict(_contract(TRANSITION))
    planted["node_name"] = CHANGE
    planted["event_bus"] = {
        "publish_topics": sorted(
            _published(_contract(TRANSITION)) | _published(_contract(CHANGE))
        )
    }
    assert CHANGE in _collisions(planted, _contract(CHANGE))
    assert len(_collisions(planted, _contract(CHANGE))) > 1
