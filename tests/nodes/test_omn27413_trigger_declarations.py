# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Each node of the OMN-27413 batch declares what triggers it (OMN-27413).

A merged node that nothing triggers never runs. For every node below, each handler route's command
topic must have a declared trigger in the contract: a tick subscription, a runtime_dispatch trigger
(external_trigger, on_demand, host_unit or callers), another node contract that publishes the topic,
or an externally_produced_topics entry naming the producer. The control test shows the reader names
no trigger for a contract that declares none.
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.unit

NODES = Path(__file__).resolve().parents[2] / "src" / "omnimarket" / "nodes"
BATCH = [
    "node_pr_landing_snapshot_effect",
    "node_lab_alarm_scheduled_effect",
    "node_review_replay_set_effect",
    "node_throughput_goal_check_compute",
    "node_test_selector_miss_collect_effect",
    "node_dev_identity_provision_effect",
    "node_house_routing_overlay_effect",
    "node_running_read_due_compute",
]
DISPATCH_TRIGGER_KEYS = ("external_trigger", "on_demand", "host_unit", "callers")


def _load(node: str) -> dict[str, Any]:
    loaded = yaml.safe_load((NODES / node / "contract.yaml").read_text("utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def _publishers_elsewhere(topic: str, own: str) -> list[str]:
    found: list[str] = []
    for path in sorted(NODES.glob("node_*/contract.yaml")):
        if path.parent.name == own:
            continue
        other = yaml.safe_load(path.read_text("utf-8"))
        bus = other.get("event_bus") if isinstance(other, dict) else None
        if isinstance(bus, dict) and topic in (bus.get("publish_topics") or []):
            found.append(path.parent.name)
    return found


def declared_triggers(contract: dict[str, Any], node: str) -> list[str]:
    """The triggers a contract declares; empty when nothing would ever run the node."""
    triggers: list[str] = []
    bus = contract.get("event_bus") or {}
    if "onex.intent.platform.runtime-tick.v1" in (bus.get("subscribe_topics") or []):
        triggers.append("runtime-tick")
    dispatch = contract.get("runtime_dispatch") or {}
    triggers += [k for k in DISPATCH_TRIGGER_KEYS if dispatch.get(k)]
    for entry in contract.get("externally_produced_topics") or []:
        if isinstance(entry, dict) and entry.get("producer"):
            triggers.append(f"external:{entry['topic']}")
    command_topic = dispatch.get("command_topic")
    if command_topic:
        triggers += [
            f"node:{p}" for p in _publishers_elsewhere(str(command_topic), node)
        ]
    return triggers


@pytest.mark.parametrize("node", BATCH)
def test_node_declares_a_trigger(node: str) -> None:
    assert declared_triggers(_load(node), node), f"{node} declares no trigger"


@pytest.mark.parametrize("node", BATCH)
def test_trigger_reader_names_none_for_an_undeclared_contract(node: str) -> None:
    bare = copy.deepcopy(_load(node))
    bare["event_bus"] = {"subscribe_topics": [], "publish_topics": []}
    bare["runtime_dispatch"] = {}
    bare.pop("externally_produced_topics", None)
    assert declared_triggers(bare, node) == []


def test_goal_check_names_the_caller_of_its_stale_and_admission_checks() -> None:
    dispatch = _load("node_throughput_goal_check_compute")["runtime_dispatch"]
    text = str(dispatch.get("external_trigger", ""))
    assert "check_goal_scope_stale" in text
    assert "check_goal_ruling_admission" in text


def test_house_routing_names_its_publisher_entry_point() -> None:
    dispatch = _load("node_house_routing_overlay_effect")["runtime_dispatch"]
    assert "publish_house_overlay_command" in str(dispatch.get("external_trigger", ""))
