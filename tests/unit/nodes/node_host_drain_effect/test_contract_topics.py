# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The contract of node_host_drain_effect declares its terminal event and the topics by role (OMN-22905)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

import omnimarket.nodes.node_host_drain_effect as node_pkg


@pytest.fixture
def contract() -> dict[str, Any]:
    path = Path(node_pkg.__file__).parent / "contract.yaml"
    loaded: dict[str, Any] = yaml.safe_load(path.read_text())
    return loaded


@pytest.mark.unit
def test_terminal_event_is_the_completed_topic(contract: dict[str, Any]) -> None:
    assert contract["terminal_event"] == "onex.evt.omnimarket.host-drain-completed.v1"
    assert contract["terminal_event"] == contract["topics"]["host_drain_completed"]


@pytest.mark.unit
def test_completed_topic_is_externally_consumed(contract: dict[str, Any]) -> None:
    assert contract["terminal_event"] in contract["externally_consumed_topics"]


@pytest.mark.unit
def test_contract_binds_both_handlers_by_a_handler_block(
    contract: dict[str, Any],
) -> None:
    """The canonical file shape ratchet reads a handler block's module: both handler files must be bound."""
    bound = {contract["handler"]["module"]}
    bound.add(contract["runner_stop_handler"]["handler"]["module"])
    base = "omnimarket.nodes.node_host_drain_effect.handlers."
    assert bound == {
        base + "handler_host_drain",
        base + "handler_idle_runner_stop",
    }
    assert contract["handler_routing"]["handlers"] == []


@pytest.mark.unit
def test_consumed_topic_is_declared_in_subscribe_topics(
    contract: dict[str, Any],
) -> None:
    """The topic the drain command is read from must be declared, or runtime topic provisioning never creates it."""
    from omnimarket.models.model_host_drain_command import load_host_drain_topic

    consumed = {entry["topic"] for entry in contract["consumed_events"]}
    assert load_host_drain_topic() in consumed
    # The runtime wires nothing for this node: its handlers take constructor ports the command line supplies.
    assert contract["event_bus"]["subscribe_topics"] == []


@pytest.mark.unit
def test_published_topics_are_declared_in_publish_topics(
    contract: dict[str, Any],
) -> None:
    published = {entry["topic"] for entry in contract["published_events"]}
    assert contract["topics"]["host_drain_completed"] in published
    assert contract["topics"]["host_drain_failed"] in published


@pytest.mark.unit
def test_failed_topic_literal_is_published_and_granted(
    contract: dict[str, Any],
) -> None:
    """A typed failure rides onex.evt.omnimarket.host-drain-failed.v1: published, and the runtime login may write it."""
    failed = "onex.evt.omnimarket.host-drain-failed.v1"
    assert failed in {entry["topic"] for entry in contract["published_events"]}
    granted = {
        (grant["name"], grant["operation"])
        for entry in contract["broker_acl_grants"]
        for grant in entry["grants"]
    }
    assert (failed, "WRITE") in granted


@pytest.mark.unit
def test_command_topic_names_its_producer(contract: dict[str, Any]) -> None:
    """The contract topic graph refuses a consumed topic nothing is declared to publish: the drain command line is the producer."""
    produced = {
        entry["topic"]: entry["producer"]
        for entry in contract["externally_produced_topics"]
    }
    assert "onex.cmd.omnimarket.host-drain-requested.v1" in produced
    assert produced["onex.cmd.omnimarket.host-drain-requested.v1"].strip()
